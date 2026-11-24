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
    fn rx_cache_spill_pages(db: *mut c_void) -> c_int;
    fn rx_tempbuf_spill_bytes(db: *mut c_void) -> c_int;
}

#[derive(Clone, Copy)]
pub struct Db(pub *mut c_void);
pub enum Bind<'a> { Blob(&'a [u8]), Text(&'a str), Int(u64) }
pub struct Statement { raw: *mut c_void, db: Db, query_id: String, ready: bool }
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
        Ok(Statement { raw, db: self, query_id, ready: false })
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
        self.ready = false;
        let rc = unsafe { rx_reset(self.raw) };
        // Capture the reset diagnostic before clearing can change it.
        let reset_error = (rc != 0).then(|| self.db.error("reset", &self.query_id, rc));
        let rc = unsafe { rx_clear_bindings(self.raw) };
        let clear_error = (rc != 0).then(|| self.db.error("clear_bindings", &self.query_id, rc));
        if let Some(error) = reset_error.or(clear_error) { return Err(error); }
        Ok(())
    }
    /// Reset does not clear bindings. Clear explicitly and require exact arity
    /// so stale values cannot bleed from one source/unit into its successor.
    /// An error leaves this statement unsteppable; the owning unit must abort.
    pub fn rebind(&mut self, bindings: &[Bind<'_>]) -> Result<()> {
        self.ready = false;
        let rc = unsafe { rx_reset(self.raw) };
        if rc != 0 { return Err(self.db.error("reset", &self.query_id, rc)); }
        let rc = unsafe { rx_clear_bindings(self.raw) };
        if rc != 0 { return Err(self.db.error("clear_bindings", &self.query_id, rc)); }
        let count = unsafe { rx_bind_parameter_count(self.raw) };
        if count < 0 || usize::try_from(count).ok() != Some(bindings.len()) {
            return Err(format!("native SQL binding arity differs query={}", self.query_id));
        }
        for (offset, binding) in bindings.iter().enumerate() {
            let i = i32::try_from(offset + 1).map_err(|_| "too many SQL bindings")?;
            let rc = unsafe { match binding {
                Bind::Blob(v) => rx_bind_blob(self.raw, i, v.as_ptr(), v.len()),
                Bind::Text(v) => rx_bind_text(self.raw, i, v.as_ptr(), v.len()),
                Bind::Int(v) => rx_bind_int64(self.raw, i, i64::try_from(*v).map_err(|_| "physical integer exceeds SQLite range")?),
            }};
            if rc != 0 { return Err(self.db.error("bind", &self.query_id, rc)); }
        }
        self.ready = true;
        Ok(())
    }
    pub fn execute(&mut self, bindings: &[Bind<'_>]) -> Result<()> {
        self.rebind(bindings)?;
        if self.step()? { self.ready = false; return Err("effect statement unexpectedly returned a row".into()); }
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
        if !self.ready { return Err("native SQL statement is not bound for execution".into()); }
        match unsafe { rx_step(self.raw) } {
            100 => Ok(true), 101 => { self.ready = false; Ok(false) },
            rc => { self.ready = false; Err(self.db.error("step", &self.query_id, rc)) },
        }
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
