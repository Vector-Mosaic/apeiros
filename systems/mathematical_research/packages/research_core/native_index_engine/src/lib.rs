//! Version-bound native Store index extension and retained bulk primitives.
mod bulk_assembly;
mod bulk_dictionary;
mod bulk_frame;
mod bulk_history;
mod bulk_merge;
mod bulk_merge_many;
mod bulk_packed;
mod bulk_prepare;
mod compact_dictionary;
mod engine;
mod model;
mod native_blocks;
mod native_error;
mod native_fields;
mod native_json;
mod native_save_scratch;
mod ordinary_bulk;
mod pages;
mod rebuild_fields;
mod resumable_hash;
mod sql;
mod strict_json;
mod temporal;
mod temporal_bulk;
mod temporal_codec;
mod temporal_directory;
use std::ffi::{c_char, c_int, c_void};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::Mutex;

unsafe extern "C" {
    fn rx_extension_init(db: *mut c_void, error: *mut *mut c_char, api: *const c_void) -> c_int;
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn sqlite3_rhindexengineprototype_init(
    db: *mut c_void,
    error: *mut *mut c_char,
    api: *const c_void,
) -> c_int {
    unsafe { rx_extension_init(db, error, api) }
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn sqlite3_extension_init(
    db: *mut c_void,
    error: *mut *mut c_char,
    api: *const c_void,
) -> c_int {
    unsafe { rx_extension_init(db, error, api) }
}
#[unsafe(no_mangle)]
pub extern "C" fn rhx_state_new() -> *mut c_void {
    Box::into_raw(Box::new(Mutex::new(engine::State::default()))).cast()
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn rhx_state_drop(state: *mut c_void) {
    if !state.is_null() {
        drop(unsafe { Box::from_raw(state.cast::<Mutex<engine::State>>()) });
    }
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn rhx_dispatch(
    db: *mut c_void,
    state: *mut c_void,
    op: c_int,
    argc: c_int,
    argv: *const *const u8,
    lengths: *const usize,
    out_len: *mut usize,
    failed: *mut c_int,
) -> *mut u8 {
    let result = catch_unwind(AssertUnwindSafe(|| -> Result<Vec<u8>, String> {
        if db.is_null() || state.is_null() || argc < 0 || argc > 2 {
            return Err("invalid extension invocation".into());
        }
        let pointers = unsafe { std::slice::from_raw_parts(argv, argc as usize) };
        let sizes = unsafe { std::slice::from_raw_parts(lengths, argc as usize) };
        let mut args = Vec::with_capacity(argc as usize);
        for (p, n) in pointers.iter().zip(sizes) {
            if p.is_null() {
                return Err("null argument buffer".into());
            }
            args.push(strict_json::value(unsafe {
                std::slice::from_raw_parts(*p, *n)
            })?);
        }
        let mutex = unsafe { &*state.cast::<Mutex<engine::State>>() };
        let mut state = mutex
            .try_lock()
            .map_err(|_| "reentrant or poisoned native index invocation")?;
        let value = state.dispatch(sql::Db(db), op, &args)?;
        serde_json::to_vec(&value).map_err(|e| format!("result encoding failed: {e}"))
    }));
    unsafe { dispatch_result(result, op, out_len, failed) }
}

/// Bounded binary arguments are supplied by the typed SQLite bridge. No JSON
/// expansion or opaque connection-pointer extraction is involved.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn rhx_dispatch_binary(
    db: *mut c_void,
    state: *mut c_void,
    op: c_int,
    argc: c_int,
    argv: *const *const u8,
    lengths: *const usize,
    out_len: *mut usize,
    failed: *mut c_int,
) -> *mut u8 {
    let result = catch_unwind(AssertUnwindSafe(|| -> Result<Vec<u8>, String> {
        if db.is_null()
            || state.is_null()
            || argc < 0
            || argc > 4
            || argv.is_null()
            || lengths.is_null()
        {
            return Err("invalid native binary invocation".into());
        }
        let pointers = unsafe { std::slice::from_raw_parts(argv, argc as usize) };
        let sizes = unsafe { std::slice::from_raw_parts(lengths, argc as usize) };
        let mut args = Vec::with_capacity(argc as usize);
        for (pointer, length) in pointers.iter().zip(sizes) {
            if pointer.is_null() {
                return Err("null native binary argument buffer".into());
            }
            args.push(unsafe { std::slice::from_raw_parts(*pointer, *length) });
        }
        let mutex = unsafe { &*state.cast::<Mutex<engine::State>>() };
        let mut state = mutex
            .try_lock()
            .map_err(|_| "reentrant or poisoned native binary invocation")?;
        state.dispatch_binary(sql::Db(db), op, &args)
    }));
    unsafe { dispatch_result(result, op, out_len, failed) }
}

unsafe fn dispatch_result(
    result: std::thread::Result<Result<Vec<u8>, String>>,
    operation: c_int,
    out_len: *mut usize,
    failed: *mut c_int,
) -> *mut u8 {
    let (is_error, data) = match result {
        Ok(Ok(data)) => (0, data),
        Ok(Err(error)) => (1, native_error::at_boundary(operation, error).into_bytes()),
        Err(_) => (
            1,
            native_error::failure(operation, native_error::Reason::InternalError,
                "native index panic; transaction must roll back").into_bytes(),
        ),
    };
    let mut data = data.into_boxed_slice();
    unsafe {
        *out_len = data.len();
        *failed = is_error;
    }
    let pointer = data.as_mut_ptr();
    std::mem::forget(data);
    pointer
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn rhx_buffer_free(pointer: *mut u8, length: usize) {
    if !pointer.is_null() {
        drop(unsafe { Box::from_raw(std::ptr::slice_from_raw_parts_mut(pointer, length)) });
    }
}

/// Internal C-shim helper: one fixed checkpoint witness block, never a database
/// handle or a whole-file allocation. The shim supplies 4096 readable bytes and
/// 32 writable output bytes; its hidden ELF declaration keeps this DSO-local.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn rhx_checkpoint_block_sha256(block: *const u8, digest: *mut u8) -> c_int {
    if block.is_null() || digest.is_null() {
        return 0;
    }
    catch_unwind(AssertUnwindSafe(|| {
        use sha2::{Digest, Sha256};
        let bytes = unsafe { std::slice::from_raw_parts(block, 4096) };
        let hashed = Sha256::digest(bytes);
        unsafe { std::ptr::copy_nonoverlapping(hashed.as_ptr(), digest, 32) };
        1
    }))
    .unwrap_or(0)
}

mod posting_segments;
