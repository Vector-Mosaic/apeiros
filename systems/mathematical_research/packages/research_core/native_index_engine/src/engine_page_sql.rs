//! Physical-page SQL templates owned by ONE native callback's View.
//!
//! An ordered writer walk can also retain one empty TEMP id interval. It
//! carries no page bytes or authentication. Every statement use resets its
//! cursor and clears all bindings; any failure discards the complete pool.
//! Nothing is retained by Stage or State.
use crate::sql::{Bind, Db, Result, Statement};

#[derive(Clone, Copy)]
#[repr(usize)]
enum Template { Overlay, Durable, Put, Retire, OrderedOverlay }
impl Template {
    fn sql(self) -> &'static str {
        match self {
            Self::Overlay => "SELECT body,removed FROM temp.rhx_stage_pages WHERE id=?",
            // A matching page needs only the forward rowid seek. On a
            // miss bounded by a later staged row, also locate the lower
            // neighbour. A branch normally has a *higher* ID than its
            // children. Do not fetch either neighbouring page's body.
            Self::OrderedOverlay => "SELECT id,CASE WHEN id=?1 THEN body END,\
                CASE WHEN id=?1 THEN removed END, CASE WHEN id>?1 THEN \
                coalesce((SELECT id FROM temp.rhx_stage_pages WHERE id<?1 \
                ORDER BY id DESC LIMIT 1),0) END FROM temp.rhx_stage_pages \
                WHERE id>=?1 ORDER BY id LIMIT 1",
            Self::Durable => "SELECT body FROM rhx_index_pages WHERE id=?",
            Self::Put => "INSERT OR REPLACE INTO temp.rhx_stage_pages VALUES(?,?,0)",
            Self::Retire => "INSERT OR REPLACE INTO temp.rhx_stage_pages VALUES(?,?,1)",
        }
    }
}

#[derive(Default)]
pub(super) struct OrderedReads {
    pub(super) requests: u64,
    pub(super) loads: u64,
    pub(super) bytes: u64,
    pub(super) gap_hits: u64,
}

// Only IDs strictly between two staged neighbours are free. Without a
// successor row SQLite returns no lower witness either, so use the actual
// probe as the lower bound. Zero precedes every valid physical page.
#[derive(Default)]
struct OverlayGap(std::ops::Range<u64>);
impl OverlayGap {
    fn record(&mut self, id: u64, previous: Option<u64>, next: Option<u64>) -> Result<()> {
        let end = next.unwrap_or(i64::MAX as u64 + 1);
        if id == 0 || id > i64::MAX as u64 || end < id || previous.is_some_and(|p|
            p >= id || next.is_none() || end == id) {
            return Err("invalid ordered native page neighbours".into());
        }
        self.0 = previous.map_or(id, |p| p + 1)..end;
        Ok(())
    }
    fn contains(&self, id: u64) -> bool { self.0.contains(&id) }
}

pub(super) struct Pool {
    db: Db,
    overlay: bool,
    statements: [Option<Statement>; 5],
    gap: OverlayGap,
    ordered: OrderedReads,
    prepares: u64,
    reuses: u64,
    errors: u64,
    finalizes: u64,
}
impl Pool {
    pub(super) fn new(db: Db, overlay: bool) -> Self {
        Self { db, overlay, statements: Default::default(),
            gap: OverlayGap::default(), ordered: OrderedReads::default(),
            prepares: 0, reuses: 0, errors: 0, finalizes: 0 }
    }
    fn clear(&mut self) {
        self.gap = OverlayGap::default();
        self.finalizes += self.statements.iter().filter(|slot| slot.is_some()).count() as u64;
        self.statements = Default::default();
    }
    fn operation<T>(&mut self, action: impl FnOnce(&mut Self) -> Result<T>) -> Result<T> {
        let result = action(self);
        if result.is_err() {
            self.errors += 1;
            self.clear();
        }
        result
    }
    fn run<T>(&mut self, template: Template,
        action: impl FnOnce(&mut Statement) -> Result<T>) -> Result<T> {
        let slot = &mut self.statements[template as usize];
        if slot.is_none() {
            *slot = Some(self.db.prepare_unbound(template.sql())?);
            self.prepares += 1;
        } else { self.reuses += 1; }
        let statement = slot.as_mut().unwrap();
        let result = action(statement);
        // A copied row may return before SQLITE_DONE. Always release that
        // cursor and its BLOB/ID bindings, including after step/type failures.
        let reset = statement.reset_and_clear();
        match (result, reset) {
            (Err(error), _) | (Ok(_), Err(error)) => Err(error),
            (Ok(value), Ok(())) => Ok(value),
        }
    }
    fn durable(&mut self, id: u64) -> Result<Vec<u8>> {
        self.run(Template::Durable, |q| {
            q.rebind(&[Bind::Int(id)])?;
            if q.step()? { Ok(Some(q.blob(0)?)) } else { Ok(None) }
        })?.ok_or_else(|| "referenced native page missing".into())
    }
    fn live_page(q: &Statement, body: i32) -> Result<Vec<u8>> {
        if q.integer(body + 1)? != 0 {
            return Err("successor references a retired native page".into());
        }
        q.blob(body)
    }
    pub(super) fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        self.operation(|pool| {
            if pool.overlay {
                let staged = pool.run(Template::Overlay, |q| {
                    q.rebind(&[Bind::Int(id)])?;
                    if !q.step()? { return Ok(None); }
                    Self::live_page(q, 0).map(Some)
                })?;
                // An overlay tombstone is an error, never durable fallback.
                if let Some(body) = staged { return Ok(body); }
            }
            pool.durable(id)
        })
    }
    pub(super) fn get_ordered(&mut self, id: u64) -> Result<Vec<u8>> {
        self.ordered.requests += 1;
        let body = self.operation(|pool| {
            if pool.overlay {
                if pool.gap.contains(id) {
                    pool.ordered.gap_hits += 1;
                } else {
                    let (previous, next, staged) = pool.run(Template::OrderedOverlay, |q| {
                        q.rebind(&[Bind::Int(id)])?;
                        if !q.step()? { return Ok((None, None, None)); }
                        let next = q.integer(0)?;
                        if next == id { return Ok((None, Some(next), Some(Self::live_page(q, 1)?))); }
                        Ok((Some(q.integer(3)?), Some(next), None))
                    })?;
                    pool.gap.record(id, previous, next)?;
                    if let Some(body) = staged { return Ok(body); }
                }
            }
            pool.durable(id)
        })?;
        self.ordered.loads += 1;
        self.ordered.bytes += body.len() as u64;
        Ok(body)
    }
    pub(super) fn end_ordered_reads(&mut self) -> OrderedReads {
        self.gap = OverlayGap::default();
        std::mem::take(&mut self.ordered)
    }
    pub(super) fn put(&mut self, id: u64, raw: &[u8]) -> Result<()> {
        self.gap = OverlayGap::default();
        self.operation(|pool| {
            if !pool.overlay { return Err("read view attempted page write".into()); }
            pool.run(Template::Put, |q| q.execute_exact(&[Bind::Int(id), Bind::Blob(raw)], 1))
        })
    }
    pub(super) fn retire(&mut self, id: u64) -> Result<()> {
        self.gap = OverlayGap::default();
        self.operation(|pool| {
            if !pool.overlay { return Err("read view attempted retirement".into()); }
            pool.run(Template::Retire, |q| q.execute_exact(&[Bind::Int(id), Bind::Blob(&[])], 1))
        })
    }
    pub(super) fn finish(&mut self) -> [(&'static str, u64); 4] {
        self.clear();
        [("ordinary_page_sql_statement_prepares", self.prepares),
         ("ordinary_page_sql_statement_reuses", self.reuses),
         ("ordinary_page_sql_statement_errors", self.errors),
         ("ordinary_page_sql_statement_finalizes", self.finalizes)]
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ordered_overlay_proves_only_the_current_empty_interval() {
        let mut gap = OverlayGap::default();
        assert!(!gap.contains(1));
        gap.record(13, Some(7), Some(42)).unwrap();
        assert!(!gap.contains(7));
        assert!(gap.contains(8) && gap.contains(12));
        assert!(gap.contains(13) && gap.contains(41));
        assert!(!gap.contains(42));
        gap.record(42, None, Some(42)).unwrap();
        assert!(!gap.contains(41) && !gap.contains(42));
        gap.record(13, Some(0), Some(42)).unwrap();
        assert!(gap.contains(1) && !gap.contains(0));
        gap.record(70, None, None).unwrap();
        assert!(!gap.contains(69));
        assert!(gap.contains(i64::MAX as u64));
        assert!(!gap.contains(i64::MAX as u64 + 1));
        assert!(gap.record(41, None, Some(37)).is_err());
        assert!(gap.record(41, Some(41), Some(42)).is_err());
        assert!(gap.record(41, Some(9), None).is_err());
        assert!(gap.record(41, Some(0), Some(41)).is_err());
    }
}
