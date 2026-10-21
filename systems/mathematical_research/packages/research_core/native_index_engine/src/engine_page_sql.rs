//! Four physical-page SQL templates owned by ONE native callback's View.
//!
//! Only prepared code is reused, never rows, page authentication, bindings or
//! snapshot authority. Every use resets its cursor and clears all bindings;
//! any failure discards the complete pool. View teardown finalizes the pool
//! before reporting its counters. Nothing is retained by Stage or State.
use crate::sql::{Bind, Db, Result, Statement};

#[derive(Clone, Copy)]
#[repr(usize)]
enum Template { Overlay, Durable, Put, Retire }
impl Template {
    fn sql(self) -> &'static str {
        match self {
            Self::Overlay => "SELECT body,removed FROM temp.rhx_stage_pages WHERE id=?",
            Self::Durable => "SELECT body FROM rhx_index_pages WHERE id=?",
            Self::Put => "INSERT OR REPLACE INTO temp.rhx_stage_pages VALUES(?,?,0)",
            Self::Retire => "INSERT OR REPLACE INTO temp.rhx_stage_pages VALUES(?,?,1)",
        }
    }
}

pub(super) struct Pool {
    db: Db,
    overlay: bool,
    statements: [Option<Statement>; 4],
    prepares: u64,
    reuses: u64,
    errors: u64,
    finalizes: u64,
}
impl Pool {
    pub(super) fn new(db: Db, overlay: bool) -> Self {
        Self { db, overlay, statements: Default::default(),
            prepares: 0, reuses: 0, errors: 0, finalizes: 0 }
    }
    fn clear(&mut self) {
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
    pub(super) fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        self.operation(|pool| {
            if pool.overlay {
                let staged = pool.run(Template::Overlay, |q| {
                    q.rebind(&[Bind::Int(id)])?;
                    if !q.step()? { return Ok(None); }
                    if q.integer(1)? != 0 {
                        return Err("successor references a retired native page".into());
                    }
                    Ok(Some(q.blob(0)?))
                })?;
                // An overlay tombstone is an error, never durable fallback.
                if let Some(body) = staged { return Ok(body); }
            }
            pool.run(Template::Durable, |q| {
                q.rebind(&[Bind::Int(id)])?;
                if q.step()? { Ok(Some(q.blob(0)?)) } else { Ok(None) }
            })?.ok_or_else(|| "referenced native page missing".into())
        })
    }
    pub(super) fn put(&mut self, id: u64, raw: &[u8]) -> Result<()> {
        self.operation(|pool| {
            if !pool.overlay { return Err("read view attempted page write".into()); }
            pool.run(Template::Put, |q| q.execute_exact(&[Bind::Int(id), Bind::Blob(raw)], 1))
        })
    }
    pub(super) fn retire(&mut self, id: u64) -> Result<()> {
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
