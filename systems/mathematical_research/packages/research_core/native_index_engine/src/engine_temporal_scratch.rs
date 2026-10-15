//! Operation-local temporal planning transport. Not authenticated index pages.
//!
//! Only the active native callback creates/consumes these records on the Store's
//! connection. TEMP storage can spill under SQLite's existing owner settings;
//! this module does not change journal/cache settings or claim a process RSS cap.
//! A successful whole-cut mutation clears its records after final publication;
//! every error requires outer rollback, and stage lifecycle also clears them.
use super::{Bind, Result, View};
use crate::sql::{Db, Statement};

const MAX_KEY: usize = 256 * 1024;
const MAX_VALUE: usize = 2 * 1024 * 1024;

#[derive(Clone, Copy)]
#[repr(usize)]
enum Template { Clear, Size, Get, Put, Remove, SeekAfter, SeekAt }
impl Template {
    fn sql(self) -> &'static str {
        match self {
            Self::Clear => "DELETE FROM temp.rhx_temporal_scratch",
            Self::Size => "SELECT length(key)+length(value) FROM temp.rhx_temporal_scratch WHERE key=?",
            Self::Get => "SELECT value FROM temp.rhx_temporal_scratch WHERE key=?",
            Self::Put => "INSERT OR REPLACE INTO temp.rhx_temporal_scratch VALUES(?,?)",
            Self::Remove => "DELETE FROM temp.rhx_temporal_scratch WHERE key=?",
            Self::SeekAfter => "SELECT key,value FROM temp.rhx_temporal_scratch WHERE key>? ORDER BY key LIMIT 1",
            Self::SeekAt => "SELECT key,value FROM temp.rhx_temporal_scratch WHERE key>=? ORDER BY key LIMIT 1",
        }
    }
}

/// Exactly seven closed templates, owned by one callback's View, never State.
/// Idle slots contain no live cursor or bound source values. Db binding prevents
/// accidental reuse with another SQLite connection even within that callback.
#[derive(Default)]
pub(in crate::engine) struct Pool {
    db: Option<Db>,
    statements: [Option<Statement>; 7],
    metrics: [u64; 2],
}
impl Pool {
    fn invalidate(&mut self) {
        self.statements = Default::default();
        self.db = None;
    }
    fn run<T>(
        &mut self,
        db: Db,
        template: Template,
        operation: impl FnOnce(&mut Statement) -> Result<T>,
    ) -> Result<T> {
        let result = (|| {
            if self.db.is_some_and(|bound| bound.0 != db.0) {
                return Err("temporal scratch statement connection differs".into());
            }
            self.db = Some(db);
            let slot = &mut self.statements[template as usize];
            if slot.is_none() {
                *slot = Some(db.prepare_unbound(template.sql())?);
                self.metrics[0] += 1;
            } else {
                self.metrics[1] += 1;
            }
            let statement = slot.as_mut().unwrap();
            let result = operation(statement);
            // This runs even for a missing row, a prefix lookahead, a malformed
            // value or a step/bind error. Preserve the original failure first.
            let reset = statement.reset_and_clear();
            match (result, reset) {
                (Err(error), _) | (Ok(_), Err(error)) => Err(error),
                (Ok(value), Ok(())) => Ok(value),
            }
        })();
        if result.is_err() {
            self.invalidate();
        }
        result
    }
}

fn statement<T>(
    view: &mut View<'_>,
    template: Template,
    operation: impl FnOnce(&mut Statement) -> Result<T>,
) -> Result<T> {
    let result = view.temporal_scratch.run(view.db, template, operation);
    // invalidate drops handles, not these unsampled diagnostics. Capture even
    // the successfully prepared/reused statement whose subsequent step failed.
    let [prepares, reuses] = std::mem::take(&mut view.temporal_scratch.metrics);
    if prepares != 0 {
        view.count("temporal_scratch_statement_prepares", prepares);
    }
    if reuses != 0 {
        view.count("temporal_scratch_statement_reuses", reuses);
    }
    result
}

fn operation<T>(view: &mut View<'_>, run: impl FnOnce(&mut View<'_>) -> Result<T>) -> Result<T> {
    let result = run(view);
    // Guards and accounting are outside individual SQL statements. Their errors
    // also discard all templates, not just the most recently selected slot.
    if result.is_err() {
        view.temporal_scratch.invalidate();
    }
    result
}

fn key_check(key: &[u8]) -> Result<()> {
    if key.is_empty() || key.len() > MAX_KEY {
        return Err("temporal scratch key exceeds its closed transport envelope".into());
    }
    Ok(())
}
fn writable(view: &View<'_>) -> Result<()> {
    if !view.overlay || !view.db.in_transaction() {
        return Err("temporal scratch requires the active Store write transaction".into());
    }
    Ok(())
}
pub(super) fn clear(view: &mut View<'_>) -> Result<()> {
    operation(view, |view| {
        writable(view)?;
        statement(view, Template::Clear, |q| q.execute(&[]))?;
        view.metrics
            .insert("temporal_scratch_current_bytes".into(), 0);
        view.metrics
            .insert("temporal_scratch_current_rows".into(), 0);
        Ok(())
    })
}
fn stored_size(view: &mut View<'_>, key: &[u8]) -> Result<Option<u64>> {
    statement(view, Template::Size, |q| {
        q.rebind(&[Bind::Blob(key)])?;
        if !q.step()? {
            return Ok(None);
        }
        let size = q.integer(0)?;
        if q.step()? {
            return Err("temporal scratch size lookup shape differs".into());
        }
        Ok(Some(size))
    })
}
fn account(view: &mut View<'_>, previous: Option<u64>, next: Option<u64>) -> Result<()> {
    let bytes = view
        .metrics
        .get("temporal_scratch_current_bytes")
        .copied()
        .unwrap_or(0)
        .checked_sub(previous.unwrap_or(0))
        .and_then(|v| v.checked_add(next.unwrap_or(0)))
        .ok_or("temporal scratch byte accounting differs")?;
    let rows = view
        .metrics
        .get("temporal_scratch_current_rows")
        .copied()
        .unwrap_or(0)
        .checked_sub(u64::from(previous.is_some()))
        .and_then(|v| v.checked_add(u64::from(next.is_some())))
        .ok_or("temporal scratch row accounting differs")?;
    view.metrics
        .insert("temporal_scratch_current_bytes".into(), bytes);
    view.metrics
        .insert("temporal_scratch_current_rows".into(), rows);
    for (name, value) in [
        ("temporal_scratch_peak_bytes", bytes),
        ("temporal_scratch_peak_rows", rows),
    ] {
        let peak = view.metrics.entry(name.into()).or_default();
        *peak = (*peak).max(value);
    }
    Ok(())
}
pub(super) fn get(view: &mut View<'_>, key: &[u8]) -> Result<Option<Vec<u8>>> {
    operation(view, |view| {
        writable(view)?;
        key_check(key)?;
        let value = statement(view, Template::Get, |q| {
            q.rebind(&[Bind::Blob(key)])?;
            if !q.step()? {
                return Ok(None);
            }
            let value = q.blob(0)?;
            if value.len() > MAX_VALUE || q.step()? {
                return Err("temporal scratch exact lookup shape differs".into());
            }
            Ok(Some(value))
        })?;
        if let Some(value) = &value {
            view.count("temporal_scratch_read_bytes", value.len() as u64);
            view.count("temporal_scratch_rows_read", 1);
        }
        Ok(value)
    })
}
pub(super) fn put(view: &mut View<'_>, key: &[u8], value: &[u8]) -> Result<()> {
    operation(view, |view| {
        writable(view)?;
        key_check(key)?;
        if value.len() > MAX_VALUE {
            return Err("temporal scratch value exceeds its closed transport envelope".into());
        }
        let previous = stored_size(view, key)?;
        statement(view, Template::Put, |q| {
            q.execute_exact(&[Bind::Blob(key), Bind::Blob(value)], 1)
        })?;
        account(view, previous, Some((key.len() + value.len()) as u64))?;
        view.count(
            "temporal_scratch_write_bytes",
            (key.len() + value.len()) as u64,
        );
        view.count("temporal_scratch_rows_written", 1);
        Ok(())
    })
}
pub(super) fn remove(view: &mut View<'_>, key: &[u8]) -> Result<()> {
    operation(view, |view| {
        writable(view)?;
        key_check(key)?;
        let previous = stored_size(view, key)?;
        statement(view, Template::Remove, |q| q.execute(&[Bind::Blob(key)]))?;
        account(view, previous, None)
    })
}
pub(super) fn seek(
    view: &mut View<'_>,
    prefix: &[u8],
    after: Option<&[u8]>,
) -> Result<Option<(Vec<u8>, Vec<u8>)>> {
    operation(view, |view| {
        writable(view)?;
        key_check(prefix)?;
        if let Some(after) = after {
            key_check(after)?;
            if !after.starts_with(prefix) {
                return Err("temporal scratch cursor escaped its namespace".into());
            }
        }
        // SELECT is bounded to one ordered record. A one-row lookahead may prove
        // namespace exhaustion; it is not a retained-index scan or query fallback.
        let (template, bound) = if let Some(after) = after {
            (Template::SeekAfter, after)
        } else {
            (Template::SeekAt, prefix)
        };
        let row = statement(view, template, |q| {
            q.rebind(&[Bind::Blob(bound)])?;
            if !q.step()? {
                return Ok(None);
            }
            let key = q.blob(0)?;
            if !key.starts_with(prefix) {
                return Ok(None);
            }
            let value = q.blob(1)?;
            key_check(&key)?;
            if value.len() > MAX_VALUE || q.step()? {
                return Err("temporal scratch ordered lookup shape differs".into());
            }
            Ok(Some((key, value)))
        })?;
        if let Some((key, value)) = &row {
            view.count("temporal_scratch_read_bytes", (key.len() + value.len()) as u64);
            view.count("temporal_scratch_rows_read", 1);
        }
        Ok(row)
    })
}
