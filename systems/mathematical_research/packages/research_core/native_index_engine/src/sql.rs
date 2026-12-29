//! Supported SQLite extension API wrappers; the caller owns the transaction.
use std::ffi::{c_char, c_int, c_void};

pub type Result<T> = std::result::Result<T, String>;
unsafe extern "C" {
    fn rx_prepare(db: *mut c_void, sql: *const c_char, n: usize, out: *mut *mut c_void) -> c_int;
    fn rx_bind_blob(stmt: *mut c_void, i: c_int, p: *const u8, n: usize) -> c_int;
    fn rx_bind_text(stmt: *mut c_void, i: c_int, p: *const u8, n: usize) -> c_int;
    fn rx_bind_int64(stmt: *mut c_void, i: c_int, n: i64) -> c_int;
    fn rx_step(stmt: *mut c_void) -> c_int;
    fn rx_finalize(stmt: *mut c_void) -> c_int;
    fn rx_reset(stmt: *mut c_void) -> c_int;
    fn rx_clear_bindings(stmt: *mut c_void) -> c_int;
    fn rx_bind_parameter_count(stmt: *mut c_void) -> c_int;
    fn rx_extended_errcode(db: *mut c_void) -> c_int;
    fn rx_column_blob(stmt: *mut c_void, i: c_int) -> *const u8;
    fn rx_column_text(stmt: *mut c_void, i: c_int) -> *const u8;
    fn rx_column_bytes(stmt: *mut c_void, i: c_int) -> c_int;
    fn rx_column_int64(stmt: *mut c_void, i: c_int) -> i64;
    fn rx_column_type(stmt: *mut c_void, i: c_int) -> c_int;
    fn rx_get_autocommit(db: *mut c_void) -> c_int;
    fn rx_immutable_read_filename(db: *mut c_void) -> *const c_char;
    fn rx_changes(db: *mut c_void) -> c_int;
    fn rx_cache_snapshot(db: *mut c_void, hits: *mut c_int, misses: *mut c_int, used: *mut c_int) -> c_int;
    fn rx_cache_write_pages(db: *mut c_void) -> c_int;
    fn rx_cache_spill_pages(db: *mut c_void) -> c_int;
    fn rx_tempbuf_spill_bytes(db: *mut c_void) -> c_int;
}

#[derive(Clone, Copy)]
pub struct Db(pub *mut c_void);
#[derive(Clone, Copy)]
pub(crate) struct CacheSnapshot {
    pub hits: u64,
    pub misses: u64,
    pub used_bytes: u64,
}
pub enum Bind<'a> { Blob(&'a [u8]), Text(&'a str), Int(u64) }
pub struct Statement { raw: *mut c_void, db: Db, query_id: String, cursor: Cursor }

// Only fresh preparation and a successful reset *and* clear can establish
// Clean. A statement which is merely done or failed still owns its bindings.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Cursor { Clean, Ready, NeedsReset }
impl Cursor {
    fn release(&mut self, reset: impl FnOnce() -> Result<()>, clear: impl FnOnce() -> Result<()>) -> Result<()> {
        *self = Self::NeedsReset;
        // Always clear, even if reset reported the preceding execution error.
        let first = reset();
        first.and(clear())?;
        *self = Self::Clean;
        Ok(())
    }
    fn begin_bind(&mut self, count: c_int, supplied: usize, query: &str) -> Result<()> {
        *self = Self::NeedsReset;
        if usize::try_from(count).ok() != Some(supplied) {
            return Err(format!("native SQL binding arity differs query={query}"));
        }
        Ok(())
    }
    fn step(&mut self, run: impl FnOnce() -> c_int, report: impl FnOnce(c_int) -> String) -> Result<bool> {
        if *self != Self::Ready { return Err("native SQL statement is not bound for execution".into()); }
        match run() {
            100 => Ok(true),
            101 => { *self = Self::NeedsReset; Ok(false) },
            rc => { *self = Self::NeedsReset; Err(report(rc)) },
        }
    }
}
/// One static SQL program, bound to the connection of its enclosing logical
/// map or plan. No cursor or parameter survives a borrow. A failed statement is
/// finalized and the original SQLite/validation error is returned to the caller.
pub(crate) struct ReusableStatement {
    db: Db,
    sql: &'static str,
    idle: std::cell::Cell<Option<Statement>>,
}
impl Clone for ReusableStatement {
    fn clone(&self) -> Self { Self::new(self.db, self.sql) }
}
impl ReusableStatement {
    pub fn new(db: Db, sql: &'static str) -> Self {
        Self { db, sql, idle: std::cell::Cell::new(None) }
    }
    pub fn run<T>(&self, bindings: &[Bind<'_>], operation: impl FnOnce(&mut Statement) -> Result<T>) -> Result<T> {
        let mut statement = match self.idle.take() {
            Some(statement) => statement,
            None => self.db.prepare_unbound(self.sql)?,
        };
        statement.rebind(bindings)?;
        let value = operation(&mut statement)?;
        statement.reset_and_clear()?;
        self.idle.set(Some(statement));
        Ok(value)
    }
    pub fn execute_exact(&self, bindings: &[Bind<'_>], expected: u64) -> Result<()> {
        self.run(bindings, |statement| {
            if statement.step()? { return Err("effect statement unexpectedly returned a row".into()); }
            self.db.expect_changes(expected)
        })
    }
}
impl Db {
    fn error(self, operation: &str, query_id: &str, rc: c_int) -> String {
        // Capture before reset/finalize can replace connection diagnostics. SQL
        // templates are identified, never printed with scientific bound values.
        let extended = unsafe { rx_extended_errcode(self.0) };
        format!("native SQLite {operation}: code={} extended={extended} query={query_id}", rc & 255)
    }
    pub fn in_transaction(self) -> bool { unsafe { rx_get_autocommit(self.0) == 0 } }
    /// The filename is borrowed from SQLite only long enough to copy it. The
    /// caller still verifies OS identity/protection before reusing audit facts.
    #[cfg(unix)]
    pub fn immutable_read_path(self) -> Option<std::path::PathBuf> {
        use std::os::unix::ffi::OsStrExt;
        let name = unsafe { rx_immutable_read_filename(self.0) };
        if name.is_null() { return None; }
        let raw = unsafe { std::ffi::CStr::from_ptr(name) }.to_bytes();
        Some(std::path::PathBuf::from(std::ffi::OsStr::from_bytes(raw)))
    }
    pub(crate) fn cache_snapshot(self) -> Option<CacheSnapshot> {
        let (mut hits, mut misses, mut used) = (0, 0, 0);
        if unsafe { rx_cache_snapshot(self.0, &mut hits, &mut misses, &mut used) } != 1 {
            return None;
        }
        Some(CacheSnapshot {
            hits: u64::try_from(hits).ok()?,
            misses: u64::try_from(misses).ok()?,
            used_bytes: u64::try_from(used).ok()?,
        })
    }
    pub fn cache_write_pages(self) -> Option<u64> {
        u64::try_from(unsafe { rx_cache_write_pages(self.0) }).ok()
    }
    pub fn cache_spill_pages(self) -> Option<u64> {
        u64::try_from(unsafe { rx_cache_spill_pages(self.0) }).ok()
    }
    pub fn tempbuf_spill_bytes(self) -> Option<u64> {
        u64::try_from(unsafe { rx_tempbuf_spill_bytes(self.0) }).ok()
    }
    pub fn prepare(self, sql: &str, bindings: &[Bind<'_>]) -> Result<Statement> {
        let mut statement = self.prepare_unbound(sql)?;
        statement.rebind(bindings)?;
        Ok(statement)
    }
    /// A connection-owned statement, reusable across bounded unit rows. Never
    /// move it to a worker thread or retain it beyond the originating connection.
    pub fn prepare_unbound(self, sql: &str) -> Result<Statement> {
        let mut raw = std::ptr::null_mut();
        let query_id = crate::model::digest(sql.as_bytes());
        let rc = unsafe { rx_prepare(self.0, sql.as_ptr().cast(), sql.len(), &mut raw) };
        if rc != 0 {
            let error = self.error("prepare", &query_id, rc);
            if !raw.is_null() { unsafe { rx_finalize(raw); } }
            return Err(error);
        }
        if raw.is_null() { return Err("native SQL template contains no statement".into()); }
        Ok(Statement { raw, db: self, query_id, cursor: Cursor::Clean })
    }
    pub fn execute(self, sql: &str, bindings: &[Bind<'_>]) -> Result<()> {
        let mut statement = self.prepare(sql, bindings)?;
        if statement.step()? { return Err("effect statement unexpectedly returned a row".into()); }
        Ok(())
    }
    pub fn execute_exact(self, sql: &str, bindings: &[Bind<'_>], expected: u64) -> Result<()> {
        self.execute(sql, bindings)?;
        self.expect_changes(expected)
    }
    fn expect_changes(self, expected: u64) -> Result<()> {
        let actual = unsafe { rx_changes(self.0) };
        if actual < 0 || actual as u64 != expected {
            return Err(format!("native persistence affected {actual} rows; expected {expected}"));
        }
        Ok(())
    }
    pub fn count(self, sql: &str) -> Result<u64> {
        let mut statement = self.prepare(sql, &[])?;
        if !statement.step()? { return Err("native count query returned no row".into()); }
        let count = statement.integer(0)?;
        if statement.step()? { return Err("native count query returned multiple rows".into()); }
        Ok(count)
    }
}
impl Statement {
    /// Release the cursor and all borrowed/scientific bindings while retaining
    /// the prepared template. Even when reset reports the preceding step error,
    /// clear bindings before returning it; callers discard the statement on any
    /// failure. The statement remains unsteppable until an explicit rebind.
    pub fn reset_and_clear(&mut self) -> Result<()> {
        self.cursor.release(|| {
            let rc = unsafe { rx_reset(self.raw) };
            if rc == 0 { Ok(()) } else { Err(self.db.error("reset", &self.query_id, rc)) }
        }, || {
            let rc = unsafe { rx_clear_bindings(self.raw) };
            if rc == 0 { Ok(()) } else { Err(self.db.error("clear_bindings", &self.query_id, rc)) }
        })
    }
    /// Reset does not clear bindings. Clear explicitly and require exact arity
    /// so stale values cannot bleed from one source/unit into its successor.
    /// An error leaves this statement unsteppable; the owning unit must abort.
    pub fn rebind(&mut self, bindings: &[Bind<'_>]) -> Result<()> {
        // The hot page and scratch pools already did this on release. Direct
        // reuse, partial binds, and failed steps must still do both operations.
        if self.cursor != Cursor::Clean { self.reset_and_clear()?; }
        // Check the current prepared program even after schema revalidation.
        let count = unsafe { rx_bind_parameter_count(self.raw) };
        self.cursor.begin_bind(count, bindings.len(), &self.query_id)?;
        for (offset, binding) in bindings.iter().enumerate() {
            let i = i32::try_from(offset + 1).map_err(|_| "too many SQL bindings")?;
            let rc = unsafe { match binding {
                Bind::Blob(v) => rx_bind_blob(self.raw, i, v.as_ptr(), v.len()),
                Bind::Text(v) => rx_bind_text(self.raw, i, v.as_ptr(), v.len()),
                Bind::Int(v) => rx_bind_int64(self.raw, i, i64::try_from(*v).map_err(|_| "physical integer exceeds SQLite range")?),
            }};
            if rc != 0 { return Err(self.db.error("bind", &self.query_id, rc)); }
        }
        self.cursor = Cursor::Ready;
        Ok(())
    }
    pub fn execute(&mut self, bindings: &[Bind<'_>]) -> Result<()> {
        self.rebind(bindings)?;
        if self.step()? { self.cursor = Cursor::NeedsReset; return Err("effect statement unexpectedly returned a row".into()); }
        Ok(())
    }
    pub fn execute_exact(&mut self, bindings: &[Bind<'_>], expected: u64) -> Result<()> {
        self.execute(bindings)?;
        let actual = unsafe { rx_changes(self.db.0) };
        if actual < 0 || actual as u64 != expected {
            return Err(format!("native persistence affected {actual} rows; expected {expected}"));
        }
        Ok(())
    }
    pub fn step(&mut self) -> Result<bool> {
        self.cursor.step(|| unsafe { rx_step(self.raw) }, |rc| self.db.error("step", &self.query_id, rc))
    }
    pub fn blob(&self, i: i32) -> Result<Vec<u8>> {
        if unsafe { rx_column_type(self.raw, i) } != 4 { return Err("expected SQLite BLOB".into()); }
        let n = unsafe { rx_column_bytes(self.raw, i) };
        if n < 0 { return Err("negative SQLite byte length".into()); }
        if n == 0 { return Ok(Vec::new()); }
        let p = unsafe { rx_column_blob(self.raw, i) };
        if p.is_null() { return Err("SQLite BLOB allocation failed".into()); }
        Ok(unsafe { std::slice::from_raw_parts(p, n as usize) }.to_vec())
    }
    pub fn text(&self, i: i32) -> Result<String> {
        if unsafe { rx_column_type(self.raw, i) } != 3 { return Err("expected SQLite TEXT".into()); }
        let n = unsafe { rx_column_bytes(self.raw, i) };
        if n < 0 { return Err("negative SQLite text length".into()); }
        if n == 0 { return Ok(String::new()); }
        let p = unsafe { rx_column_text(self.raw, i) };
        if p.is_null() { return Err("SQLite TEXT allocation failed".into()); }
        String::from_utf8(unsafe { std::slice::from_raw_parts(p, n as usize) }.to_vec()).map_err(|_| "SQLite text is not UTF-8".into())
    }
    pub fn integer(&self, i: i32) -> Result<u64> {
        if unsafe { rx_column_type(self.raw, i) } != 1 { return Err("expected SQLite INTEGER".into()); }
        u64::try_from(unsafe { rx_column_int64(self.raw, i) }).map_err(|_| "negative SQLite integer".into())
    }
}
impl Drop for Statement { fn drop(&mut self) { unsafe { rx_finalize(self.raw); } } }

#[cfg(test)]
mod tests {
    use super::*;

    fn cannot_step(cursor: &mut Cursor) {
        let result = cursor.step(|| panic!("unbound cursor entered SQLite"), |_| unreachable!());
        assert!(result.unwrap_err().contains("not bound"));
    }

    #[test]
    fn clean_is_established_only_after_both_cleanup_calls_succeed() {
        for (reset_failed, clear_failed) in [(true, true), (true, false), (false, true), (false, false)] {
            let mut cursor = Cursor::Ready;
            let mut cleared = false;
            let result = cursor.release(
                || if reset_failed { Err("reset".into()) } else { Ok(()) },
                || {
                    cleared = true;
                    if clear_failed { Err("clear".into()) } else { Ok(()) }
                },
            );
            assert!(cleared);
            assert_eq!(cursor == Cursor::Clean, !reset_failed && !clear_failed);
            if reset_failed { assert_eq!(result.unwrap_err(), "reset"); }
            else if clear_failed { assert_eq!(result.unwrap_err(), "clear"); }
            else { result.unwrap(); }
            cannot_step(&mut cursor);
        }
    }

    #[test]
    fn live_bind_arity_and_partial_binding_never_retain_previous_readiness() {
        let mut cursor = Cursor::Clean;
        for (current, given, valid) in [
            (2, 2, true), (3, 2, false), (1, 2, false), (2, 1, false),
            (-1, 0, false), (0, 0, true), (3, 3, true),
        ] {
            assert_eq!(cursor.begin_bind(current, given, "template").is_ok(), valid);
            // A failure while binding any argument still requires cleanup.
            assert_eq!(cursor, Cursor::NeedsReset);
            cannot_step(&mut cursor);
            cursor.release(|| Ok(()), || Ok(())).unwrap();
        }
    }

    #[test]
    fn row_done_busy_locked_interrupt_schema_and_extended_errors_preserve_step_rules() {
        for rc in [101, 5, 6, 9, 17, 19, 517] {
            let mut cursor = Cursor::Ready;
            assert!(cursor.step(|| 100, |_| unreachable!()).unwrap());
            assert_eq!(cursor, Cursor::Ready);
            let result = cursor.step(|| rc, |code| code.to_string());
            if rc == 101 { assert!(!result.unwrap()); }
            else { assert_eq!(result.unwrap_err(), rc.to_string()); }
            assert_eq!(cursor, Cursor::NeedsReset);
            cannot_step(&mut cursor);
            cursor.release(|| Ok(()), || Ok(())).unwrap();
            assert_eq!(cursor, Cursor::Clean);
        }
    }
}
