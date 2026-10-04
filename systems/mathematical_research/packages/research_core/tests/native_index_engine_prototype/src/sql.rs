//! Supported SQLite extension API wrappers; the caller owns the transaction.
use std::ffi::{c_char, c_int, c_void, CStr};

pub type Result<T> = std::result::Result<T, String>;
unsafe extern "C" {
    fn rx_prepare(db: *mut c_void, sql: *const c_char, n: usize, out: *mut *mut c_void) -> c_int;
    fn rx_bind_blob(stmt: *mut c_void, i: c_int, p: *const u8, n: usize) -> c_int;
    fn rx_bind_text(stmt: *mut c_void, i: c_int, p: *const u8, n: usize) -> c_int;
    fn rx_bind_int64(stmt: *mut c_void, i: c_int, n: i64) -> c_int;
    fn rx_step(stmt: *mut c_void) -> c_int;
    fn rx_finalize(stmt: *mut c_void) -> c_int;
    fn rx_column_blob(stmt: *mut c_void, i: c_int) -> *const u8;
    fn rx_column_text(stmt: *mut c_void, i: c_int) -> *const u8;
    fn rx_column_bytes(stmt: *mut c_void, i: c_int) -> c_int;
    fn rx_column_int64(stmt: *mut c_void, i: c_int) -> i64;
    fn rx_column_type(stmt: *mut c_void, i: c_int) -> c_int;
    fn rx_errmsg(db: *mut c_void) -> *const c_char;
    fn rx_get_autocommit(db: *mut c_void) -> c_int;
    fn rx_changes(db: *mut c_void) -> c_int;
    fn rx_cache_spill_pages(db: *mut c_void) -> c_int;
    fn rx_tempbuf_spill_bytes(db: *mut c_void) -> c_int;
}

#[derive(Clone, Copy)]
pub struct Db(pub *mut c_void);
pub enum Bind<'a> { Blob(&'a [u8]), Text(&'a str), Int(u64) }
pub struct Statement { raw: *mut c_void, db: Db }
impl Db {
    fn error(self) -> String {
        unsafe { CStr::from_ptr(rx_errmsg(self.0)).to_string_lossy().into_owned() }
    }
    pub fn in_transaction(self) -> bool { unsafe { rx_get_autocommit(self.0) == 0 } }
    pub fn cache_spill_pages(self) -> Option<u64> {
        u64::try_from(unsafe { rx_cache_spill_pages(self.0) }).ok()
    }
    pub fn tempbuf_spill_bytes(self) -> Option<u64> {
        u64::try_from(unsafe { rx_tempbuf_spill_bytes(self.0) }).ok()
    }
    pub fn prepare(self, sql: &str, bindings: &[Bind<'_>]) -> Result<Statement> {
        let mut raw = std::ptr::null_mut();
        let rc = unsafe { rx_prepare(self.0, sql.as_ptr().cast(), sql.len(), &mut raw) };
        if rc != 0 { return Err(self.error()); }
        let statement = Statement { raw, db: self };
        for (offset, binding) in bindings.iter().enumerate() {
            let i = i32::try_from(offset + 1).map_err(|_| "too many SQL bindings")?;
            let rc = unsafe { match binding {
                Bind::Blob(v) => rx_bind_blob(raw, i, v.as_ptr(), v.len()),
                Bind::Text(v) => rx_bind_text(raw, i, v.as_ptr(), v.len()),
                Bind::Int(v) => rx_bind_int64(raw, i, i64::try_from(*v).map_err(|_| "physical integer exceeds SQLite range")?),
            }};
            if rc != 0 { return Err(self.error()); }
        }
        Ok(statement)
    }
    pub fn execute(self, sql: &str, bindings: &[Bind<'_>]) -> Result<()> {
        let mut statement = self.prepare(sql, bindings)?;
        if statement.step()? { return Err("effect statement unexpectedly returned a row".into()); }
        Ok(())
    }
    pub fn execute_exact(self, sql: &str, bindings: &[Bind<'_>], expected: u64) -> Result<()> {
        self.execute(sql, bindings)?;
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
    pub fn step(&mut self) -> Result<bool> {
        match unsafe { rx_step(self.raw) } {
            100 => Ok(true), 101 => Ok(false), _ => Err(self.db.error()),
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
