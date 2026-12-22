//! Small owned binding to the system's existing SQLite foundation. Statements
//! own their bindings and copy SQLite-owned columns before stepping again.
use crate::{Error, Result};
use std::ffi::{CStr, CString, c_char, c_int, c_void};
use std::path::Path;
use std::ptr;

#[link(name = "sqlite3")]
unsafe extern "C" {
    fn sqlite3_open_v2(
        name: *const c_char,
        db: *mut *mut c_void,
        flags: c_int,
        vfs: *const c_char,
    ) -> c_int;
    fn sqlite3_close_v2(db: *mut c_void) -> c_int;
    fn sqlite3_errmsg(db: *mut c_void) -> *const c_char;
    fn sqlite3_busy_timeout(db: *mut c_void, ms: c_int) -> c_int;
    fn sqlite3_prepare_v2(
        db: *mut c_void,
        sql: *const c_char,
        length: c_int,
        stmt: *mut *mut c_void,
        tail: *mut *const c_char,
    ) -> c_int;
    fn sqlite3_finalize(stmt: *mut c_void) -> c_int;
    fn sqlite3_reset(stmt: *mut c_void) -> c_int;
    fn sqlite3_step(stmt: *mut c_void) -> c_int;
    fn sqlite3_bind_text(
        stmt: *mut c_void,
        index: c_int,
        text: *const c_char,
        bytes: c_int,
        destructor: *const c_void,
    ) -> c_int;
    fn sqlite3_bind_blob(
        stmt: *mut c_void,
        index: c_int,
        data: *const c_void,
        bytes: c_int,
        destructor: *const c_void,
    ) -> c_int;
    fn sqlite3_bind_int64(stmt: *mut c_void, index: c_int, value: i64) -> c_int;
    fn sqlite3_bind_null(stmt: *mut c_void, index: c_int) -> c_int;
    fn sqlite3_column_count(stmt: *mut c_void) -> c_int;
    fn sqlite3_column_type(stmt: *mut c_void, col: c_int) -> c_int;
    fn sqlite3_column_int64(stmt: *mut c_void, col: c_int) -> i64;
    fn sqlite3_column_text(stmt: *mut c_void, col: c_int) -> *const u8;
    fn sqlite3_column_blob(stmt: *mut c_void, col: c_int) -> *const c_void;
    fn sqlite3_column_bytes(stmt: *mut c_void, col: c_int) -> c_int;
    fn sqlite3_exec(
        db: *mut c_void,
        sql: *const c_char,
        callback: *const c_void,
        context: *mut c_void,
        error: *mut *mut c_char,
    ) -> c_int;
    fn sqlite3_last_insert_rowid(db: *mut c_void) -> i64;
    fn sqlite3_backup_init(
        destination: *mut c_void,
        destination_name: *const c_char,
        source: *mut c_void,
        source_name: *const c_char,
    ) -> *mut c_void;
    fn sqlite3_backup_step(backup: *mut c_void, pages: c_int) -> c_int;
    fn sqlite3_backup_remaining(backup: *mut c_void) -> c_int;
    fn sqlite3_backup_pagecount(backup: *mut c_void) -> c_int;
    fn sqlite3_backup_finish(backup: *mut c_void) -> c_int;
}

/// SQLite owns the copy transaction; both connections outlive its handle.
pub struct Backup<'a> {
    raw: *mut c_void,
    _destination: &'a Db,
    _source: &'a Db,
}
pub struct BackupProgress {
    pub complete: bool,
    pub remaining: i64,
    pub total: i64,
}
impl Backup<'_> {
    pub fn step(&mut self, pages: i32) -> Result<BackupProgress> {
        if pages <= 0 {
            return Err(Error::new(
                "invalid_arguments",
                "Copy step requires a positive page count",
            ));
        }
        let code = unsafe { sqlite3_backup_step(self.raw, pages) };
        if code != 0 && code != 101 {
            return Err(Error::new(
                if code == 5 || code == 6 {
                    "index_fork_busy"
                } else {
                    "index_fork_copy_failed"
                },
                "SQLite could not complete this copy step; preserve the unpublished partial and inspect its progress",
            ));
        }
        Ok(BackupProgress {
            complete: code == 101,
            remaining: unsafe { sqlite3_backup_remaining(self.raw) }.into(),
            total: unsafe { sqlite3_backup_pagecount(self.raw) }.into(),
        })
    }
    pub fn finish(mut self) -> Result<()> {
        let code = unsafe { sqlite3_backup_finish(self.raw) };
        self.raw = ptr::null_mut();
        if code != 0 {
            return Err(Error::new(
                "index_fork_copy_failed",
                "SQLite copy finalization failed",
            ));
        }
        Ok(())
    }
}
impl Drop for Backup<'_> {
    fn drop(&mut self) {
        if !self.raw.is_null() {
            unsafe {
                sqlite3_backup_finish(self.raw);
            }
        }
    }
}

#[derive(Clone, Debug)]
pub enum Cell {
    Text(String),
    Integer(i64),
    Blob(Vec<u8>),
    Null,
}
impl Cell {
    pub fn text(&self) -> Result<&str> {
        if let Self::Text(v) = self {
            Ok(v)
        } else {
            Err(Error::new("index_corrupt", "Expected indexed text"))
        }
    }
    pub fn integer(&self) -> Result<i64> {
        if let Self::Integer(v) = self {
            Ok(*v)
        } else {
            Err(Error::new("index_corrupt", "Expected indexed integer"))
        }
    }
    pub fn blob(&self) -> Result<&[u8]> {
        if let Self::Blob(v) = self {
            Ok(v)
        } else {
            Err(Error::new("index_corrupt", "Expected indexed bytes"))
        }
    }
}
impl From<&str> for Cell {
    fn from(v: &str) -> Self {
        Self::Text(v.into())
    }
}
impl From<String> for Cell {
    fn from(v: String) -> Self {
        Self::Text(v)
    }
}
impl From<i64> for Cell {
    fn from(v: i64) -> Self {
        Self::Integer(v)
    }
}

pub struct Db {
    raw: *mut c_void,
}
pub struct Statement<'a> {
    raw: *mut c_void,
    db: &'a Db,
}
impl Drop for Db {
    fn drop(&mut self) {
        unsafe {
            sqlite3_close_v2(self.raw);
        }
    }
}
impl Drop for Statement<'_> {
    fn drop(&mut self) {
        unsafe {
            sqlite3_finalize(self.raw);
        }
    }
}

impl Db {
    pub fn backup_from<'a>(&'a self, source: &'a Db) -> Result<Backup<'a>> {
        let main = c"main";
        let raw =
            unsafe { sqlite3_backup_init(self.raw, main.as_ptr(), source.raw, main.as_ptr()) };
        if raw.is_null() {
            return Err(Error::new(
                "index_fork_copy_failed",
                "SQLite could not initialize the index copy",
            ));
        }
        Ok(Backup {
            raw,
            _destination: self,
            _source: source,
        })
    }
    pub fn open(path: &Path, writable: bool) -> Result<Self> {
        use std::os::unix::ffi::OsStrExt;
        let name = CString::new(path.as_os_str().as_bytes())
            .map_err(|_| Error::new("invalid_path", "NUL in index path"))?;
        let mut raw = ptr::null_mut();
        let result = unsafe {
            sqlite3_open_v2(
                name.as_ptr(),
                &mut raw,
                if writable { 2 | 4 } else { 1 },
                ptr::null(),
            )
        };
        if result != 0 {
            if !raw.is_null() {
                unsafe {
                    sqlite3_close_v2(raw);
                }
            }
            return Err(Error::new(
                "index_unavailable",
                "Cannot open selected discovery index",
            ));
        }
        let db = Self { raw };
        unsafe {
            sqlite3_busy_timeout(db.raw, 30_000);
        }
        Ok(db)
    }
    fn failure(&self) -> Error {
        // SQLite's diagnostic concerns SQL/index files, never source text or provider credentials.
        let detail = unsafe { CStr::from_ptr(sqlite3_errmsg(self.raw)) }.to_string_lossy();
        let message = if detail.contains("locked") || detail.contains("busy") {
            "Selected index is busy; retry the same exact operation"
        } else if detail.contains("no such") {
            "Selected index schema or SQLite capability is unavailable"
        } else {
            "Selected index operation failed; preserve its inputs and inspect the owning index"
        };
        Error::new("index_error", message)
    }
    pub fn exec(&self, sql: &str) -> Result<()> {
        let sql = CString::new(sql).map_err(|_| Error::new("invalid_sql", "NUL in SQL"))?;
        let code = unsafe {
            sqlite3_exec(
                self.raw,
                sql.as_ptr(),
                ptr::null(),
                ptr::null_mut(),
                ptr::null_mut(),
            )
        };
        if code != 0 {
            Err(self.failure())
        } else {
            Ok(())
        }
    }
    pub fn prepare<'a>(&'a self, sql: &str, args: &[Cell]) -> Result<Statement<'a>> {
        let sql = CString::new(sql).map_err(|_| Error::new("invalid_sql", "NUL in SQL"))?;
        let mut raw = ptr::null_mut();
        let code =
            unsafe { sqlite3_prepare_v2(self.raw, sql.as_ptr(), -1, &mut raw, ptr::null_mut()) };
        if code != 0 {
            return Err(self.failure());
        }
        let mut stmt = Statement { raw, db: self };
        for (i, value) in args.iter().enumerate() {
            stmt.bind((i + 1) as c_int, value)?;
        }
        Ok(stmt)
    }
    pub fn run(&self, sql: &str, args: &[Cell]) -> Result<()> {
        let mut stmt = self.prepare(sql, args)?;
        while stmt.next()?.is_some() {}
        Ok(())
    }
    pub fn rows(&self, sql: &str, args: &[Cell]) -> Result<Vec<Vec<Cell>>> {
        let mut stmt = self.prepare(sql, args)?;
        let mut rows = Vec::new();
        while let Some(row) = stmt.next()? {
            rows.push(row);
        }
        Ok(rows)
    }
    pub fn scalar(&self, sql: &str, args: &[Cell]) -> Result<i64> {
        self.rows(sql, args)?
            .first()
            .and_then(|v| v.first())
            .ok_or_else(|| Error::new("index_corrupt", "Missing scalar"))?
            .integer()
    }
    pub fn last_id(&self) -> i64 {
        unsafe { sqlite3_last_insert_rowid(self.raw) }
    }
}
impl Statement<'_> {
    fn bind(&mut self, i: c_int, value: &Cell) -> Result<()> {
        // SQLITE_TRANSIENT makes each binding independent of the caller's value.
        let transient = (-1isize) as *const c_void;
        let code = unsafe {
            match value {
                Cell::Text(v) => sqlite3_bind_text(
                    self.raw,
                    i,
                    v.as_ptr().cast(),
                    i32::try_from(v.len()).map_err(|_| {
                        Error::new("input_too_large", "Text exceeds SQLite length domain")
                    })?,
                    transient,
                ),
                Cell::Blob(v) => sqlite3_bind_blob(
                    self.raw,
                    i,
                    v.as_ptr().cast(),
                    i32::try_from(v.len()).map_err(|_| {
                        Error::new("input_too_large", "Bytes exceed SQLite length domain")
                    })?,
                    transient,
                ),
                Cell::Integer(v) => sqlite3_bind_int64(self.raw, i, *v),
                Cell::Null => sqlite3_bind_null(self.raw, i),
            }
        };
        if code != 0 {
            return Err(self.db.failure());
        }
        Ok(())
    }

    /// Run a unique-key read to completion. SQLite reset retains all bindings,
    /// so parameter one is replaced and the remaining query scope stays fixed.
    pub fn lookup(&mut self, key: &Cell) -> Result<Option<Vec<Cell>>> {
        if unsafe { sqlite3_reset(self.raw) } != 0 {
            return Err(self.db.failure());
        }
        self.bind(1, key)?;
        let row = self.next()?;
        if row.is_some() && self.next()?.is_some() {
            return Err(Error::new("index_corrupt", "Nonunique indexed lookup"));
        }
        Ok(row)
    }

    pub fn next(&mut self) -> Result<Option<Vec<Cell>>> {
        let code = unsafe { sqlite3_step(self.raw) };
        if code == 101 {
            return Ok(None);
        }
        if code != 100 {
            return Err(self.db.failure());
        }
        let count = unsafe { sqlite3_column_count(self.raw) };
        let mut values = Vec::with_capacity(count as usize);
        for col in 0..count {
            let kind = unsafe { sqlite3_column_type(self.raw, col) };
            let value =
                match kind {
                    1 => Cell::Integer(unsafe { sqlite3_column_int64(self.raw, col) }),
                    3 | 4 => {
                        let len = unsafe { sqlite3_column_bytes(self.raw, col) } as usize;
                        let ptr = unsafe {
                            if kind == 3 {
                                sqlite3_column_text(self.raw, col)
                            } else {
                                sqlite3_column_blob(self.raw, col).cast()
                            }
                        };
                        let bytes = if len == 0 {
                            Vec::new()
                        } else {
                            if ptr.is_null() {
                                return Err(Error::new("index_corrupt", "Null indexed content"));
                            }
                            unsafe { std::slice::from_raw_parts(ptr, len) }.to_vec()
                        };
                        if kind == 3 {
                            Cell::Text(String::from_utf8(bytes).map_err(|_| {
                                Error::new("index_corrupt", "Non-UTF8 indexed text")
                            })?)
                        } else {
                            Cell::Blob(bytes)
                        }
                    }
                    5 => Cell::Null,
                    _ => return Err(Error::new("index_corrupt", "Unsupported SQLite value type")),
                };
            values.push(value);
        }
        Ok(Some(values))
    }
}
