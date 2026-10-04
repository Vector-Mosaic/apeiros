//! Operation-local temporal planning transport. Not authenticated index pages.
//!
//! Only the active native callback creates/consumes these records on the Store's
//! connection. TEMP storage can spill under SQLite's existing owner settings;
//! this module does not change journal/cache settings or claim a process RSS cap.
//! A successful whole-cut mutation clears its records after final publication;
//! every error requires outer rollback, and stage lifecycle also clears them.
use super::{Bind, Result, View};

const MAX_KEY: usize = 256 * 1024;
const MAX_VALUE: usize = 2 * 1024 * 1024;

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
    writable(view)?;
    view.db
        .execute("DELETE FROM temp.rhx_temporal_scratch", &[])?;
    view.metrics
        .insert("temporal_scratch_current_bytes".into(), 0);
    view.metrics
        .insert("temporal_scratch_current_rows".into(), 0);
    Ok(())
}
fn stored_size(view: &View<'_>, key: &[u8]) -> Result<Option<u64>> {
    let mut q = view.db.prepare(
        "SELECT length(key)+length(value) FROM temp.rhx_temporal_scratch WHERE key=?",
        &[Bind::Blob(key)],
    )?;
    let size = if q.step()? { Some(q.integer(0)?) } else { None };
    if q.step()? {
        return Err("temporal scratch size lookup shape differs".into());
    }
    Ok(size)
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
    writable(view)?;
    key_check(key)?;
    let mut q = view.db.prepare(
        "SELECT value FROM temp.rhx_temporal_scratch WHERE key=?",
        &[Bind::Blob(key)],
    )?;
    let value = if q.step()? { Some(q.blob(0)?) } else { None };
    if value.as_ref().is_some_and(|v| v.len() > MAX_VALUE) || q.step()? {
        return Err("temporal scratch exact lookup shape differs".into());
    }
    if let Some(value) = &value {
        view.count("temporal_scratch_read_bytes", value.len() as u64);
        view.count("temporal_scratch_rows_read", 1);
    }
    Ok(value)
}
pub(super) fn put(view: &mut View<'_>, key: &[u8], value: &[u8]) -> Result<()> {
    writable(view)?;
    key_check(key)?;
    if value.len() > MAX_VALUE {
        return Err("temporal scratch value exceeds its closed transport envelope".into());
    }
    let previous = stored_size(view, key)?;
    view.db.execute_exact(
        "INSERT OR REPLACE INTO temp.rhx_temporal_scratch VALUES(?,?)",
        &[Bind::Blob(key), Bind::Blob(value)],
        1,
    )?;
    account(view, previous, Some((key.len() + value.len()) as u64))?;
    view.count(
        "temporal_scratch_write_bytes",
        (key.len() + value.len()) as u64,
    );
    view.count("temporal_scratch_rows_written", 1);
    Ok(())
}
pub(super) fn remove(view: &mut View<'_>, key: &[u8]) -> Result<()> {
    writable(view)?;
    key_check(key)?;
    let previous = stored_size(view, key)?;
    view.db.execute(
        "DELETE FROM temp.rhx_temporal_scratch WHERE key=?",
        &[Bind::Blob(key)],
    )?;
    account(view, previous, None)
}
pub(super) fn seek(
    view: &mut View<'_>,
    prefix: &[u8],
    after: Option<&[u8]>,
) -> Result<Option<(Vec<u8>, Vec<u8>)>> {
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
    let (sql, bound) = if let Some(after) = after {
        (
            "SELECT key,value FROM temp.rhx_temporal_scratch WHERE key>? ORDER BY key LIMIT 1",
            after,
        )
    } else {
        (
            "SELECT key,value FROM temp.rhx_temporal_scratch WHERE key>=? ORDER BY key LIMIT 1",
            prefix,
        )
    };
    let mut q = view.db.prepare(sql, &[Bind::Blob(bound)])?;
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
    view.count(
        "temporal_scratch_read_bytes",
        (key.len() + value.len()) as u64,
    );
    view.count("temporal_scratch_rows_read", 1);
    Ok(Some((key, value)))
}
