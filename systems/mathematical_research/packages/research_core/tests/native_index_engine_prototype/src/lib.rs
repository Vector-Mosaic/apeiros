//! Disposable, explicitly experimental Store index extension. No production hook.
mod engine;
mod model;
mod pages;
mod sql;
mod strict_json;
mod temporal;
mod temporal_directory;
use std::ffi::{c_char, c_int, c_void};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::Mutex;

unsafe extern "C" {
    fn rx_extension_init(db: *mut c_void, error: *mut *mut c_char, api: *const c_void) -> c_int;
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn sqlite3_rhindexengineprototype_init(db: *mut c_void, error: *mut *mut c_char, api: *const c_void) -> c_int {
    unsafe { rx_extension_init(db, error, api) }
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn sqlite3_extension_init(db: *mut c_void, error: *mut *mut c_char, api: *const c_void) -> c_int {
    unsafe { rx_extension_init(db, error, api) }
}
#[unsafe(no_mangle)]
pub extern "C" fn rhx_state_new() -> *mut c_void {
    Box::into_raw(Box::new(Mutex::new(engine::State::default()))).cast()
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn rhx_state_drop(state: *mut c_void) {
    if !state.is_null() { drop(unsafe { Box::from_raw(state.cast::<Mutex<engine::State>>()) }); }
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn rhx_dispatch(db: *mut c_void, state: *mut c_void, op: c_int, argc: c_int,
    argv: *const *const u8, lengths: *const usize, out_len: *mut usize, failed: *mut c_int) -> *mut u8 {
    let result = catch_unwind(AssertUnwindSafe(|| -> Result<Vec<u8>, String> {
        if db.is_null() || state.is_null() || argc < 0 || argc > 2 { return Err("invalid extension invocation".into()); }
        let pointers = unsafe { std::slice::from_raw_parts(argv, argc as usize) };
        let sizes = unsafe { std::slice::from_raw_parts(lengths, argc as usize) };
        let mut args = Vec::with_capacity(argc as usize);
        for (p, n) in pointers.iter().zip(sizes) {
            if p.is_null() { return Err("null argument buffer".into()); }
            args.push(strict_json::value(unsafe { std::slice::from_raw_parts(*p, *n) })?);
        }
        let mutex = unsafe { &*state.cast::<Mutex<engine::State>>() };
        let mut state = mutex.try_lock().map_err(|_| "reentrant or poisoned native index invocation")?;
        let value = state.dispatch(sql::Db(db), op, &args)?;
        serde_json::to_vec(&value).map_err(|e| format!("result encoding failed: {e}"))
    }));
    let (is_error, data) = match result {
        Ok(Ok(data)) => (0, data),
        Ok(Err(error)) => (1, error.into_bytes()),
        Err(_) => (1, b"native index panic; transaction must roll back".to_vec()),
    };
    let mut data = data.into_boxed_slice();
    unsafe { *out_len = data.len(); *failed = is_error; }
    let pointer = data.as_mut_ptr();
    std::mem::forget(data);
    pointer
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn rhx_buffer_free(pointer: *mut u8, length: usize) {
    if !pointer.is_null() { drop(unsafe { Box::from_raw(std::ptr::slice_from_raw_parts_mut(pointer, length)) }); }
}
