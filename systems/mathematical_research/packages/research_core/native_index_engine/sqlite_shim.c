/* Native SQLite extension bridge. SQLite owns the originating connection;
 * Rust owns the opaque engine state. No CPython layout or connection-pointer
 * extraction, transaction commit, rollback, or connection hook lives here.
 * Rust exports the public sqlite3_*_init entrypoints and forwards to this file.
 */
#include <sqlite3ext.h>

#include <limits.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#ifndef SQLITE_DIRECTONLY
#error "The native index experiment requires SQLITE_DIRECTONLY support"
#endif

/* Everything in this bridge is internal to its extension, not an external ABI.
 * On ELF a default-visible Rust no_mangle definition is otherwise preemptible:
 * loading two releases can route both shims through the first one's state and
 * dispatcher. Hidden declarations bind these references to this DSO and keep
 * its definitions out of other DSOs' symbol lookup. This also protects the
 * reverse Rust-to-C callbacks, initializer and this DSO's SQLite API pointer.
 * Place the pragma after system headers so their external APIs are unaffected.
 * The public sqlite3_*_init entrypoints remain exported by Rust.
 */
#if defined(__ELF__)
#pragma GCC visibility push(hidden)
#endif

SQLITE_EXTENSION_INIT1

extern void *rhx_state_new(void);
extern void rhx_state_drop(void *state);
extern unsigned char *rhx_dispatch(void *db, void *state, int operation, int argc,
                                  const unsigned char **argv,
                                  const size_t *lengths, size_t *output_length,
                                  int *failed);
extern unsigned char *rhx_dispatch_binary(void *db, void *state, int operation, int argc,
                                  const unsigned char **argv,
                                  const size_t *lengths, size_t *output_length,
                                  int *failed);
extern void rhx_buffer_free(unsigned char *buffer, size_t length);

#define RHX_ARGUMENT_BYTES ((size_t)64 * 1024 * 1024)

typedef struct RhxShared {
    sqlite3 *db;
    void *state;
    size_t references;
    int ready;
} RhxShared;

typedef struct RhxRegistration {
    RhxShared *shared;
    int operation;
    int arity;
    int binary;
} RhxRegistration;

/* Registration and callbacks obey SQLite's connection-serialization contract.
 * The initializer owns one reference until every registration is accounted for.
 */
static void rhx_release(RhxShared *shared) {
    if (shared != NULL && --shared->references == 0) {
        rhx_state_drop(shared->state);
        sqlite3_free(shared);
    }
}

static void rhx_destroy_registration(void *opaque) {
    RhxRegistration *registration = (RhxRegistration *)opaque;
    if (registration != NULL) {
        rhx_release(registration->shared);
        sqlite3_free(registration);
    }
}

/* SQLite TEXT storage can contain malformed bytes. Requesting UTF-8 from the
 * value API does not replace explicit scalar-valid UTF-8 validation.
 */
static int rhx_valid_utf8(const unsigned char *bytes, size_t length) {
    size_t offset = 0;
    while (offset < length) {
        uint32_t scalar, minimum;
        size_t trailing, index;
        const unsigned char first = bytes[offset++];
        if (first < 0x80) continue;
        if (first >= 0xc2 && first <= 0xdf) {
            scalar = first & 0x1f; minimum = 0x80; trailing = 1;
        } else if (first >= 0xe0 && first <= 0xef) {
            scalar = first & 0x0f; minimum = 0x800; trailing = 2;
        } else if (first >= 0xf0 && first <= 0xf4) {
            scalar = first & 0x07; minimum = 0x10000; trailing = 3;
        } else return 0;
        if (trailing > length - offset) return 0;
        for (index = 0; index < trailing; ++index) {
            const unsigned char next = bytes[offset++];
            if ((next & 0xc0) != 0x80) return 0;
            scalar = (scalar << 6) | (next & 0x3f);
        }
        if (scalar < minimum || scalar > 0x10ffff ||
            (scalar >= 0xd800 && scalar <= 0xdfff)) return 0;
    }
    return 1;
}

static void rhx_callback(sqlite3_context *context, int argc,
                         sqlite3_value **values) {
    RhxRegistration *registration =
        (RhxRegistration *)sqlite3_user_data(context);
    const unsigned char *arguments[4] = {NULL, NULL, NULL, NULL};
    size_t lengths[4] = {0, 0, 0, 0};
    unsigned char final_flag = 0;
    unsigned char hash_has_state = 1;
    size_t total = 0, output_length = 0;
    size_t argument_total_limit;
    unsigned char *output;
    int index, failed = 0;
    sqlite3 *db = sqlite3_context_db_handle(context);
    if (registration == NULL || registration->shared == NULL ||
        registration->shared->db != db || argc != registration->arity ||
        argc < 0 || argc > 3) {
        sqlite3_result_error(context, "native index callback binding differs", -1);
        return;
    }
    if (!registration->shared->ready) {
        sqlite3_result_error(context, "native index initialization is incomplete", -1);
        return;
    }
    /* Packed transport has separately bounded descriptor TEXT and run BLOB.
     * Neither argument grows beyond the existing envelope; native admission
     * charges their actual copies/decoding before allocation. */
    argument_total_limit = registration->operation == 17
        ? RHX_ARGUMENT_BYTES * 2 : RHX_ARGUMENT_BYTES;
    for (index = 0; index < argc; ++index) {
        int bytes;
        /* save_content is JSON, JSON, BLOB with a JSON response. The first
         * two values retain the strict TEXT validation below. */
        if (registration->binary && !(registration->operation == 14 && index < 2) && !(registration->operation == 17 && index == 0)) {
            if (registration->operation == 12 && index == 2) {
                sqlite3_int64 flag;
                if (sqlite3_value_type(values[index]) != SQLITE_INTEGER ||
                    ((flag = sqlite3_value_int64(values[index])) != 0 && flag != 1)) {
                    sqlite3_result_error(context, "native hash final flag must be integer zero or one", -1);
                    return;
                }
                final_flag = (unsigned char)flag;
                arguments[index] = &final_flag;
                lengths[index] = 1;
                continue;
            }
            if (registration->operation == 12 && index == 0 &&
                sqlite3_value_type(values[index]) == SQLITE_NULL) {
                arguments[index] = (const unsigned char *)"";
                hash_has_state = 0;
                continue;
            }
            if (sqlite3_value_type(values[index]) != SQLITE_BLOB) {
                sqlite3_result_error(context, "native binary arguments must be BLOB", -1);
                return;
            }
            arguments[index] = sqlite3_value_blob(values[index]);
            bytes = sqlite3_value_bytes(values[index]);
            if (bytes < 0 || (size_t)bytes > RHX_ARGUMENT_BYTES ||
                (size_t)bytes > argument_total_limit - total) {
                sqlite3_result_error_toobig(context);
                return;
            }
            if (arguments[index] == NULL) {
                if (bytes != 0) { sqlite3_result_error_nomem(context); return; }
                arguments[index] = (const unsigned char *)"";
            }
            lengths[index] = (size_t)bytes;
            total += lengths[index];
            continue;
        }
        if (sqlite3_value_type(values[index]) != SQLITE_TEXT) {
            sqlite3_result_error(context, "native index arguments must be TEXT", -1);
            return;
        }
        arguments[index] = sqlite3_value_text(values[index]);
        if (arguments[index] == NULL) {
            sqlite3_result_error_nomem(context);
            return;
        }
        bytes = sqlite3_value_bytes(values[index]);
        if (bytes < 0 || (size_t)bytes > RHX_ARGUMENT_BYTES ||
            (size_t)bytes > argument_total_limit - total) {
            sqlite3_result_error_toobig(context);
            return;
        }
        lengths[index] = (size_t)bytes;
        total += lengths[index];
        if (!rhx_valid_utf8(arguments[index], lengths[index])) {
            sqlite3_result_error(context, "native index argument is not strict UTF-8", -1);
            return;
        }
    }
    if (registration->operation == 12) {
        /* An empty/truncated BLOB is NOT an absent checkpoint. */
        arguments[3] = &hash_has_state;
        lengths[3] = 1;
    }
    output = (registration->binary ? rhx_dispatch_binary : rhx_dispatch)(db, registration->shared->state,
                          registration->operation, argc + (registration->operation == 12), arguments, lengths,
                          &output_length, &failed);
    if (output == NULL) {
        sqlite3_result_error_nomem(context);
        return;
    }
    /* Read-response bounds belong to the engine. SQLite's signed-length API is
     * the only output bound here; do not turn the request bound into a read cap.
     */
    if (output_length > INT_MAX) {
        sqlite3_result_error_toobig(context);
    } else if ((!registration->binary || registration->operation == 14 || registration->operation == 16 || registration->operation == 17 || failed) && !rhx_valid_utf8(output, output_length)) {
        sqlite3_result_error(context, "native index response is not strict UTF-8", -1);
    } else if (failed) {
        sqlite3_result_error(context, (const char *)output, (int)output_length);
    } else if (registration->binary && registration->operation != 14 && registration->operation != 16 && registration->operation != 17) {
        sqlite3_result_blob(context, output, (int)output_length, SQLITE_TRANSIENT);
    } else {
        sqlite3_result_text(context, (const char *)output, (int)output_length,
                            SQLITE_TRANSIENT);
    }
    rhx_buffer_free(output, output_length);
}

/* Called by the two Rust-exported SQLite extension entrypoints. A function's
 * registration destructor owns its reference even if create_function_v2 fails.
 */
int rx_extension_init(sqlite3 *db, char **error,
                      const sqlite3_api_routines *api) {
    static const struct {
        const char *name;
        int arity;
        int operation;
        int binary;
    } functions[] = {
        {"rhx_apply_delta", 2, 1, 0}, {"rhx_read", 2, 2, 0},
        {"rhx_finalize", 2, 3, 0}, {"rhx_abort", 0, 4, 0},
        {"rhx_import", 1, 5, 0}, {"rhx_configure", 1, 6, 0},
        {"rhx_stats", 0, 7, 0}, {"rhx_temporal_guard", 1, 8, 0},
        {"rhx_bulk_prepare", 1, 9, 1}, {"rhx_bulk_construct", 1, 10, 0},
        {"rhx_bulk_control", 1, 11, 0}, {"rhx_sha256_step", 3, 12, 1},
        {"rhx_rebuild_reduce", 1, 13, 0}, {"rhx_save_content", 3, 14, 1},
        {"rhx_rebuild_manifest", 1, 15, 0},
        {"rhx_bulk_inspect_sorted", 1, 16, 1}, {"rhx_bulk_packed", 2, 17, 1},
        {"rhx_seed_normalize", 1, 18, 0}
    };
    RhxShared *shared;
    sqlite3_stmt *active;
    size_t index;
    int result = SQLITE_OK;
    SQLITE_EXTENSION_INIT2(api);
    if (error != NULL) *error = NULL;
    if (sqlite3_libversion_number() < 3031000) {
        if (error != NULL) *error = sqlite3_mprintf("native index requires SQLite 3.31 or newer");
        return SQLITE_ERROR;
    }
    /* Registration rollback must be possible before a failed load unloads the
     * library. SQLite forbids replacing/removing functions while a VM is busy.
     * Load via the connection API while idle, not SELECT load_extension(...).
     */
    for (active = sqlite3_next_stmt(db, NULL); active != NULL;
         active = sqlite3_next_stmt(db, active)) {
        if (sqlite3_stmt_busy(active)) {
            if (error != NULL) *error = sqlite3_mprintf("native index load requires an idle connection");
            return SQLITE_BUSY;
        }
    }
    shared = (RhxShared *)sqlite3_malloc64(sizeof(*shared));
    if (shared == NULL) return SQLITE_NOMEM;
    shared->db = db;
    shared->references = 1;
    shared->ready = 0;
    shared->state = rhx_state_new();
    if (shared->state == NULL) {
        sqlite3_free(shared);
        return SQLITE_NOMEM;
    }
    for (index = 0; index < sizeof(functions) / sizeof(functions[0]); ++index) {
        RhxRegistration *registration =
            (RhxRegistration *)sqlite3_malloc64(sizeof(*registration));
        if (registration == NULL) { result = SQLITE_NOMEM; break; }
        registration->shared = shared;
        registration->operation = functions[index].operation;
        registration->arity = functions[index].arity;
        registration->binary = functions[index].binary;
        ++shared->references;
        result = sqlite3_create_function_v2(db, functions[index].name,
            functions[index].arity, SQLITE_UTF8 | SQLITE_DIRECTONLY,
            registration, rhx_callback, NULL, NULL, rhx_destroy_registration);
        if (result != SQLITE_OK) break;
    }
    if (result != SQLITE_OK) {
        size_t installed = index;
        int cleanup_failed = 0;
        while (installed > 0) {
            int removed;
            --installed;
            removed = sqlite3_create_function_v2(db, functions[installed].name,
                functions[installed].arity, SQLITE_UTF8 | SQLITE_DIRECTONLY,
                NULL, NULL, NULL, NULL, NULL);
            if (removed != SQLITE_OK) cleanup_failed = 1;
        }
        if (cleanup_failed) {
            /* Never let SQLite unload code while it still owns a callback.
             * The remaining registrations stay fail-closed (ready == 0);
             * the loader must require a successful rhx_configure before use.
             */
            result = SQLITE_OK;
        } else if (error != NULL) {
            *error = sqlite3_mprintf("native index registration failed (%d)", result);
        }
    } else shared->ready = 1;
    rhx_release(shared);
    return result;
}

/* Rust only receives handles created or supplied by the supported SQLite API.
 * Bindings copy their bytes; column views remain valid only until the owning
 * statement advances, is reset, or is finalized, and must be copied in Rust.
 */
int rx_prepare(void *db, const char *sql, size_t length, void **statement) {
    sqlite3_stmt *prepared = NULL;
    int result;
    if (statement == NULL) return SQLITE_MISUSE;
    *statement = NULL;
    if (db == NULL || sql == NULL) return SQLITE_MISUSE;
    if (length > INT_MAX) return SQLITE_TOOBIG;
    result = sqlite3_prepare_v2((sqlite3 *)db, sql, (int)length, &prepared, NULL);
    *statement = prepared;
    return result;
}
int rx_bind_blob(void *statement, int index, const unsigned char *bytes,
                 size_t length) {
    if (length > INT_MAX) return SQLITE_TOOBIG;
    if (statement == NULL || (bytes == NULL && length != 0)) return SQLITE_MISUSE;
    /* A zero-length blob must remain a BLOB, never become SQL NULL. */
    return sqlite3_bind_blob((sqlite3_stmt *)statement, index,
        bytes != NULL ? bytes : (const unsigned char *)"", (int)length,
        SQLITE_TRANSIENT);
}
int rx_bind_text(void *statement, int index, const unsigned char *bytes,
                 size_t length) {
    if (length > INT_MAX) return SQLITE_TOOBIG;
    if (statement == NULL || (bytes == NULL && length != 0)) return SQLITE_MISUSE;
    return sqlite3_bind_text((sqlite3_stmt *)statement, index,
        bytes != NULL ? (const char *)bytes : "", (int)length,
        SQLITE_TRANSIENT);
}
int rx_bind_int64(void *statement, int index, int64_t value) {
    return sqlite3_bind_int64((sqlite3_stmt *)statement, index, (sqlite3_int64)value);
}
int rx_step(void *statement) { return sqlite3_step((sqlite3_stmt *)statement); }
const void *rx_column_blob(void *statement, int column) {
    return sqlite3_column_blob((sqlite3_stmt *)statement, column);
}
int rx_column_bytes(void *statement, int column) {
    return sqlite3_column_bytes((sqlite3_stmt *)statement, column);
}
int64_t rx_column_int64(void *statement, int column) {
    return (int64_t)sqlite3_column_int64((sqlite3_stmt *)statement, column);
}
const unsigned char *rx_column_text(void *statement, int column) {
    return sqlite3_column_text((sqlite3_stmt *)statement, column);
}
int rx_column_type(void *statement, int column) {
    return sqlite3_column_type((sqlite3_stmt *)statement, column);
}
int rx_finalize(void *statement) { return sqlite3_finalize((sqlite3_stmt *)statement); }
int rx_reset(void *statement) { return sqlite3_reset((sqlite3_stmt *)statement); }
int rx_clear_bindings(void *statement) { return sqlite3_clear_bindings((sqlite3_stmt *)statement); }
int rx_bind_parameter_count(void *statement) { return sqlite3_bind_parameter_count((sqlite3_stmt *)statement); }
int rx_extended_errcode(void *db) { return sqlite3_extended_errcode((sqlite3 *)db); }
const char *rx_errmsg(void *db) { return sqlite3_errmsg((sqlite3 *)db); }
int rx_get_autocommit(void *db) { return sqlite3_get_autocommit((sqlite3 *)db); }
/* Only a caller-opened immutable, read-only main database is eligible for
 * cross-call audit proof reuse. This does not change connection flags. */
const char *rx_immutable_read_filename(void *db) {
    const char *name = sqlite3_db_filename((sqlite3 *)db, "main");
    if (name == NULL || name[0] == '\0' ||
        sqlite3_db_readonly((sqlite3 *)db, "main") != 1 ||
        !sqlite3_uri_boolean(name, "immutable", 0)) return NULL;
    return name;
}
int rx_changes(void *db) { return sqlite3_changes((sqlite3 *)db); }
/* Read-only connection-wide spill observations. Unsupported verbs are absent,
 * not zero spill. Never reset SQLite's counters or change its cache settings. */
int rx_cache_spill_pages(void *db) {
    int current = 0, highwater = 0;
#ifdef SQLITE_DBSTATUS_CACHE_SPILL
    if (sqlite3_db_status((sqlite3 *)db, SQLITE_DBSTATUS_CACHE_SPILL,
                         &current, &highwater, 0) == SQLITE_OK)
        return current;
#endif
    return -1;
}
int rx_tempbuf_spill_bytes(void *db) {
    int current = 0, highwater = 0;
#ifdef SQLITE_DBSTATUS_TEMPBUF_SPILL
    if (sqlite3_db_status((sqlite3 *)db, SQLITE_DBSTATUS_TEMPBUF_SPILL,
                         &current, &highwater, 0) == SQLITE_OK)
        return current;
#endif
    return -1;
}

#if defined(__ELF__)
#pragma GCC visibility pop
#endif
