/* Native SQLite extension bridge. SQLite owns the originating connection;
 * Rust owns the opaque engine state. No CPython layout or connection-pointer
 * extraction, transaction commit, rollback, or connection hook lives here.
 * Rust exports the public sqlite3_*_init entrypoints and forwards to this file.
 */
#if defined(__linux__) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif
#include <sqlite3ext.h>

#include <limits.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#if defined(__linux__)
#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>
#endif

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
extern int rhx_checkpoint_block_sha256(const unsigned char *block, unsigned char *digest);

#define RHX_ARGUMENT_BYTES ((size_t)64 * 1024 * 1024)

typedef struct RhxCheckpoint RhxCheckpoint;
typedef struct RhxShared {
    sqlite3 *db;
    void *state;
    size_t references;
    int ready;
    RhxCheckpoint *checkpoint;
} RhxShared;

typedef struct RhxRegistration {
    RhxShared *shared;
    int operation;
    int arity;
    int binary;
} RhxRegistration;

static int rhx_checkpoint_dispose(RhxShared *shared);
static void rhx_checkpoint_callback(sqlite3_context *context, int argc,
                                     sqlite3_value **values);

/* Registration and callbacks obey SQLite's connection-serialization contract.
 * The initializer owns one reference until every registration is accounted for.
 */
static void rhx_release(RhxShared *shared) {
    if (shared != NULL && --shared->references == 0) {
        /* Callers finish/abort before closing the source. An outstanding
         * backup can defer source destruction; this is only a last safeguard. */
        if (rhx_checkpoint_dispose(shared) != SQLITE_OK && shared->checkpoint != NULL) return;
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
        {"rhx_seed_normalize", 1, 18, 0},
        {"rhx_profile_adopt", 1, 19, 0},
        {"rhx_checkpoint_backup_begin", 6, 101, 0},
        {"rhx_checkpoint_backup_step", 1, 102, 0},
        {"rhx_checkpoint_backup_finish", 0, 103, 0},
        {"rhx_checkpoint_backup_abort", 0, 104, 0}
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
    shared->checkpoint = NULL;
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
            registration, functions[index].operation >= 101
                ? rhx_checkpoint_callback : rhx_callback,
            NULL, NULL, rhx_destroy_registration);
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

/* A checkpoint destination is an unpublished, caller-custodied Linux inode.
 * This VFS never opens a pathname, creates a sidecar, or exposes its connection.
 * Its logical locks are not interprocess locks: exclusive custody of the two
 * supplied descriptors and source transaction belongs to the Store owner.
 * Witnesses are process-local unfinished evidence, not crash-resumable state.
 */
#if defined(__linux__) && SQLITE_VERSION_NUMBER >= 3034000
#define RHX_CHECKPOINT_BLOCK 4096
#define RHX_CHECKPOINT_RECORD 40
#define RHX_CHECKPOINT_CACHE 128
#define RHX_CHECKPOINT_MAX_PAGES 65536
#define RHX_CHECKPOINT_MAIN "rhx-checkpoint-main"

typedef struct RhxDigestEntry {
    sqlite3_int64 index;
    unsigned char digest[32];
    int used;
    int dirty;
} RhxDigestEntry;

struct RhxCheckpoint {
    sqlite3_vfs vfs;
    sqlite3_vfs *base;
    char vfs_name[80];
    sqlite3 *destination;
    sqlite3_backup *backup;
    int stage_fd;
    int digest_fd;
    dev_t stage_device, digest_device;
    ino_t stage_inode, digest_inode;
    int registered, opened, done, poisoned;
    int remaining, pagecount;
    sqlite3_int64 bytes, records;
    sqlite3_int64 xwrite_calls, xwrite_bytes, stage_pwrite_calls;
    sqlite3_int64 digest_pwrite_calls, digest_pwrite_bytes;
    unsigned char zero_digest[32];
    RhxDigestEntry cache[RHX_CHECKPOINT_CACHE];
};

typedef struct RhxCheckpointFile {
    sqlite3_file file;
    RhxCheckpoint *session;
    int lock;
} RhxCheckpointFile;

static int rhx_checkpoint_fail(RhxCheckpoint *session, int result) {
    session->poisoned = 1;
    return result;
}

static int rhx_fd_range(sqlite3_int64 offset, size_t count) {
    return offset >= 0 && count <= (size_t)INT64_MAX &&
        offset <= INT64_MAX - (sqlite3_int64)count &&
        (sqlite3_int64)(off_t)offset == offset &&
        (sqlite3_int64)(off_t)(offset + (sqlite3_int64)count) == offset + (sqlite3_int64)count;
}

/* These transfers neither change the caller's shared file offset nor retry a
 * partially failed backup operation. EINTR only retries the interrupted syscall. */
static int rhx_fd_read_exact(int fd, void *buffer, size_t count, sqlite3_int64 offset) {
    unsigned char *out = (unsigned char *)buffer;
    size_t copied = 0;
    if (!rhx_fd_range(offset, count)) return SQLITE_IOERR_READ;
    while (copied < count) {
        ssize_t got = pread(fd, out + copied, count - copied, (off_t)(offset + (sqlite3_int64)copied));
        if (got < 0 && errno == EINTR) continue;
        if (got <= 0) return SQLITE_IOERR_READ;
        copied += (size_t)got;
    }
    return SQLITE_OK;
}

static int rhx_fd_write_exact(RhxCheckpoint *session, int witness,
                              const void *buffer, size_t count, sqlite3_int64 offset) {
    const unsigned char *in = (const unsigned char *)buffer;
    size_t copied = 0;
    int fd = witness ? session->digest_fd : session->stage_fd;
    sqlite3_int64 *calls = witness ? &session->digest_pwrite_calls : &session->stage_pwrite_calls;
    if (!rhx_fd_range(offset, count)) return SQLITE_IOERR_WRITE;
    while (copied < count) {
        ssize_t put;
        if (*calls == INT64_MAX) return SQLITE_IOERR_WRITE;
        ++*calls; /* Count actual attempts, including interrupted/short syscalls. */
        put = pwrite(fd, in + copied, count - copied, (off_t)(offset + (sqlite3_int64)copied));
        if (put < 0 && errno == EINTR) continue;
        if (put <= 0) return SQLITE_IOERR_WRITE;
        if (witness) {
            if (session->digest_pwrite_bytes > INT64_MAX - put) return SQLITE_IOERR_WRITE;
            session->digest_pwrite_bytes += put;
        }
        copied += (size_t)put;
    }
    return SQLITE_OK;
}

static void rhx_record_marker(unsigned char *record, sqlite3_int64 index) {
    uint64_t marker = (uint64_t)index + 1;
    int byte;
    for (byte = 0; byte < 8; ++byte) record[byte] = (unsigned char)(marker >> (byte * 8));
}

static int rhx_digest_flush_entry(RhxCheckpoint *session, RhxDigestEntry *entry) {
    unsigned char records[RHX_CHECKPOINT_CACHE * RHX_CHECKPOINT_RECORD];
    sqlite3_int64 first;
    int count, preceding, result;
    if (!entry->used || !entry->dirty) return SQLITE_OK;
    first = entry->index;
    /* Cache slots wrap, but only exact consecutive logical indices belong to
     * this batch. Sequential eviction flushes all 128 records in one transfer;
     * arbitrary rewrites stop at a clean, absent or differently indexed slot. */
    for (preceding = 0; preceding < RHX_CHECKPOINT_CACHE - 1 && first > 0; ++preceding) {
        RhxDigestEntry *previous = &session->cache[(uint64_t)(first - 1) % RHX_CHECKPOINT_CACHE];
        if (!previous->used || !previous->dirty || previous->index != first - 1) break;
        --first;
    }
    for (count = 0; count < RHX_CHECKPOINT_CACHE; ++count) {
        sqlite3_int64 index = first + count;
        RhxDigestEntry *current = &session->cache[(uint64_t)index % RHX_CHECKPOINT_CACHE];
        unsigned char *record = records + count * RHX_CHECKPOINT_RECORD;
        if (!current->used || !current->dirty || current->index != index) break;
        rhx_record_marker(record, index);
        memcpy(record + 8, current->digest, 32);
    }
    result = rhx_fd_write_exact(session, 1, records,
        (size_t)count * RHX_CHECKPOINT_RECORD, first * RHX_CHECKPOINT_RECORD);
    if (result != SQLITE_OK) return rhx_checkpoint_fail(session, result);
    /* A partial/failed transfer leaves every dirty bit set and poisons the
     * session. Only the fully written, exact-index batch becomes clean. */
    for (preceding = 0; preceding < count; ++preceding) {
        sqlite3_int64 index = first + preceding;
        RhxDigestEntry *current = &session->cache[(uint64_t)index % RHX_CHECKPOINT_CACHE];
        if (current->used && current->dirty && current->index == index) current->dirty = 0;
    }
    return SQLITE_OK;
}

static int rhx_digest_slot(RhxCheckpoint *session, sqlite3_int64 index, int load,
                           RhxDigestEntry **out) {
    RhxDigestEntry *entry = &session->cache[(uint64_t)index % RHX_CHECKPOINT_CACHE];
    unsigned char record[RHX_CHECKPOINT_RECORD], marker[8];
    int result;
    if (index < 0 || index > INT64_MAX / RHX_CHECKPOINT_RECORD - 1)
        return rhx_checkpoint_fail(session, SQLITE_IOERR_WRITE);
    if (entry->used && entry->index == index) { *out = entry; return SQLITE_OK; }
    result = rhx_digest_flush_entry(session, entry);
    if (result != SQLITE_OK) return result;
    entry->used = 0;
    if (load) {
        if (index >= session->records) return rhx_checkpoint_fail(session, SQLITE_IOERR_READ);
        result = rhx_fd_read_exact(session->digest_fd, record, sizeof(record), index * RHX_CHECKPOINT_RECORD);
        rhx_record_marker(marker, index);
        if (result != SQLITE_OK || memcmp(record, marker, 8) != 0)
            return rhx_checkpoint_fail(session, SQLITE_IOERR_READ);
        memcpy(entry->digest, record + 8, 32);
    }
    entry->index = index;
    entry->used = 1;
    entry->dirty = 0;
    *out = entry;
    return SQLITE_OK;
}

static int rhx_digest_set(RhxCheckpoint *session, sqlite3_int64 index,
                          const unsigned char *digest) {
    RhxDigestEntry *entry;
    int result = rhx_digest_slot(session, index, 0, &entry);
    if (result != SQLITE_OK) return result;
    memcpy(entry->digest, digest, 32);
    entry->dirty = 1;
    return SQLITE_OK;
}

static sqlite3_int64 rhx_block_count(sqlite3_int64 bytes) {
    return bytes / RHX_CHECKPOINT_BLOCK + (bytes % RHX_CHECKPOINT_BLOCK != 0);
}

/* Sparse gaps have explicit zero-block witnesses, never a missing=trusted rule. */
static int rhx_digest_extend(RhxCheckpoint *session, sqlite3_int64 count) {
    while (session->records < count) {
        int result = rhx_digest_set(session, session->records, session->zero_digest);
        if (result != SQLITE_OK) return result;
        ++session->records;
    }
    return SQLITE_OK;
}

static int rhx_checkpoint_block(RhxCheckpoint *session, sqlite3_int64 index,
                                unsigned char *block) {
    sqlite3_int64 start = index * RHX_CHECKPOINT_BLOCK;
    unsigned char digest[32];
    RhxDigestEntry *entry;
    int result;
    memset(block, 0, RHX_CHECKPOINT_BLOCK);
    if (start >= session->bytes) return SQLITE_OK;
    result = rhx_fd_read_exact(session->stage_fd, block,
        (size_t)(session->bytes - start < RHX_CHECKPOINT_BLOCK ? session->bytes - start : RHX_CHECKPOINT_BLOCK), start);
    if (result != SQLITE_OK) return rhx_checkpoint_fail(session, result);
    result = rhx_digest_slot(session, index, 1, &entry);
    if (result != SQLITE_OK) return result;
    if (!rhx_checkpoint_block_sha256(block, digest) || memcmp(digest, entry->digest, 32) != 0)
        return rhx_checkpoint_fail(session, SQLITE_IOERR_READ);
    return SQLITE_OK;
}

static int rhx_checkpoint_read(sqlite3_file *file, void *buffer, int amount, sqlite3_int64 offset) {
    RhxCheckpoint *session = ((RhxCheckpointFile *)file)->session;
    unsigned char block[RHX_CHECKPOINT_BLOCK], *out = (unsigned char *)buffer;
    int copied = 0, short_read;
    if (session->poisoned || amount < 0 || !rhx_fd_range(offset, (size_t)amount))
        return rhx_checkpoint_fail(session, SQLITE_IOERR_READ);
    memset(out, 0, (size_t)amount);
    short_read = offset > session->bytes || (sqlite3_int64)amount > session->bytes - offset;
    while (copied < amount && offset + copied < session->bytes) {
        sqlite3_int64 at = offset + copied, index = at / RHX_CHECKPOINT_BLOCK;
        int within = (int)(at % RHX_CHECKPOINT_BLOCK), take = RHX_CHECKPOINT_BLOCK - within;
        int result;
        if (take > amount - copied) take = amount - copied;
        if ((sqlite3_int64)take > session->bytes - at) take = (int)(session->bytes - at);
        result = rhx_checkpoint_block(session, index, block);
        if (result != SQLITE_OK) return result;
        memcpy(out + copied, block + within, (size_t)take);
        copied += take;
    }
    return short_read ? SQLITE_IOERR_SHORT_READ : SQLITE_OK;
}

static int rhx_checkpoint_write(sqlite3_file *file, const void *buffer, int amount, sqlite3_int64 offset) {
    RhxCheckpoint *session = ((RhxCheckpointFile *)file)->session;
    const unsigned char *input = (const unsigned char *)buffer;
    unsigned char block[RHX_CHECKPOINT_BLOCK], digest[32];
    int copied = 0, result;
    if (session->poisoned || amount < 0 || !rhx_fd_range(offset, (size_t)amount))
        return rhx_checkpoint_fail(session, SQLITE_IOERR_WRITE);
    if (session->xwrite_calls == INT64_MAX || session->xwrite_bytes > INT64_MAX - amount)
        return rhx_checkpoint_fail(session, SQLITE_IOERR_WRITE);
    ++session->xwrite_calls;
    if (amount == 0) return SQLITE_OK;
    result = rhx_digest_extend(session, rhx_block_count(offset + amount));
    if (result != SQLITE_OK) return result;
    while (copied < amount) {
        sqlite3_int64 at = offset + copied, index = at / RHX_CHECKPOINT_BLOCK;
        int within = (int)(at % RHX_CHECKPOINT_BLOCK), take = RHX_CHECKPOINT_BLOCK - within;
        if (take > amount - copied) take = amount - copied;
        /* A full replacement is witnessed directly from its input. A partial
         * replacement must authenticate the previous block before merging. */
        if (within != 0 || take != RHX_CHECKPOINT_BLOCK) {
            result = rhx_checkpoint_block(session, index, block);
            if (result != SQLITE_OK) return result;
        }
        memcpy(block + within, input + copied, (size_t)take);
        if (!rhx_checkpoint_block_sha256(block, digest))
            return rhx_checkpoint_fail(session, SQLITE_IOERR_WRITE);
        result = rhx_digest_set(session, index, digest);
        if (result != SQLITE_OK) return result;
        copied += take;
    }
    /* Each block occurs once in this input, so every partial merge above saw
     * the previous file bytes. Preserve SQLite's complete I/O unit instead of
     * turning witness granularity into one data syscall per 4 KiB block. Any
     * failure invalidates the session, including already-updated witnesses. */
    result = rhx_fd_write_exact(session, 0, input, (size_t)amount, offset);
    if (result != SQLITE_OK) return rhx_checkpoint_fail(session, result);
    if (offset + amount > session->bytes) session->bytes = offset + amount;
    session->xwrite_bytes += amount;
    return SQLITE_OK;
}

static int rhx_checkpoint_truncate(sqlite3_file *file, sqlite3_int64 bytes) {
    RhxCheckpoint *session = ((RhxCheckpointFile *)file)->session;
    sqlite3_int64 count;
    unsigned char block[RHX_CHECKPOINT_BLOCK], digest[32];
    int result, slot;
    if (session->poisoned || !rhx_fd_range(bytes, 0))
        return rhx_checkpoint_fail(session, SQLITE_IOERR_TRUNCATE);
    count = rhx_block_count(bytes);
    if (bytes < session->bytes && bytes % RHX_CHECKPOINT_BLOCK != 0) {
        result = rhx_checkpoint_block(session, count - 1, block);
        if (result != SQLITE_OK) return result;
        memset(block + bytes % RHX_CHECKPOINT_BLOCK, 0,
            RHX_CHECKPOINT_BLOCK - (size_t)(bytes % RHX_CHECKPOINT_BLOCK));
        if (!rhx_checkpoint_block_sha256(block, digest))
            return rhx_checkpoint_fail(session, SQLITE_IOERR_TRUNCATE);
        result = rhx_digest_set(session, count - 1, digest);
        if (result != SQLITE_OK) return result;
    }
    result = rhx_digest_extend(session, count);
    if (result != SQLITE_OK) return result;
    if (ftruncate(session->stage_fd, (off_t)bytes) != 0)
        return rhx_checkpoint_fail(session, SQLITE_IOERR_TRUNCATE);
    session->bytes = bytes;
    for (slot = 0; slot < RHX_CHECKPOINT_CACHE; ++slot)
        if (session->cache[slot].used && session->cache[slot].index >= count)
            session->cache[slot].used = session->cache[slot].dirty = 0;
    session->records = count;
    if (ftruncate(session->digest_fd, (off_t)(count * RHX_CHECKPOINT_RECORD)) != 0)
        return rhx_checkpoint_fail(session, SQLITE_IOERR_TRUNCATE);
    return SQLITE_OK;
}

static int rhx_checkpoint_flush(RhxCheckpoint *session) {
    int slot, result;
    if (session->poisoned) return SQLITE_IOERR;
    for (slot = 0; slot < RHX_CHECKPOINT_CACHE; ++slot) {
        result = rhx_digest_flush_entry(session, &session->cache[slot]);
        if (result != SQLITE_OK) return result;
    }
    if (ftruncate(session->digest_fd, (off_t)(session->records * RHX_CHECKPOINT_RECORD)) != 0 ||
        fsync(session->stage_fd) != 0 || fsync(session->digest_fd) != 0)
        return rhx_checkpoint_fail(session, SQLITE_IOERR_FSYNC);
    return SQLITE_OK;
}

static int rhx_checkpoint_sync(sqlite3_file *file, int flags) {
    (void)flags;
    return rhx_checkpoint_flush(((RhxCheckpointFile *)file)->session);
}
static int rhx_checkpoint_size(sqlite3_file *file, sqlite3_int64 *size) {
    RhxCheckpoint *session = ((RhxCheckpointFile *)file)->session;
    struct stat entry;
    if (fstat(session->stage_fd, &entry) != 0 || entry.st_size != session->bytes)
        return rhx_checkpoint_fail(session, SQLITE_IOERR_FSTAT);
    *size = session->bytes;
    return SQLITE_OK;
}
static int rhx_checkpoint_file_close(sqlite3_file *file) {
    /* Session owns the dup through final witness/header work after SQLite close. */
    file->pMethods = NULL;
    return SQLITE_OK;
}
static int rhx_checkpoint_lock(sqlite3_file *file, int lock) {
    RhxCheckpointFile *bound = (RhxCheckpointFile *)file;
    if (lock > bound->lock) bound->lock = lock;
    return SQLITE_OK;
}
static int rhx_checkpoint_unlock(sqlite3_file *file, int lock) {
    ((RhxCheckpointFile *)file)->lock = lock;
    return SQLITE_OK;
}
static int rhx_checkpoint_reserved(sqlite3_file *file, int *reserved) {
    *reserved = ((RhxCheckpointFile *)file)->lock >= SQLITE_LOCK_RESERVED;
    return SQLITE_OK;
}
static int rhx_checkpoint_control(sqlite3_file *file, int operation, void *argument) {
    (void)file; (void)operation; (void)argument;
    return SQLITE_NOTFOUND;
}
static int rhx_checkpoint_sector(sqlite3_file *file) { (void)file; return 4096; }
static int rhx_checkpoint_characteristics(sqlite3_file *file) { (void)file; return 0; }
static const sqlite3_io_methods rhx_checkpoint_io = {
    .iVersion = 1, .xClose = rhx_checkpoint_file_close,
    .xRead = rhx_checkpoint_read, .xWrite = rhx_checkpoint_write,
    .xTruncate = rhx_checkpoint_truncate, .xSync = rhx_checkpoint_sync,
    .xFileSize = rhx_checkpoint_size, .xLock = rhx_checkpoint_lock,
    .xUnlock = rhx_checkpoint_unlock, .xCheckReservedLock = rhx_checkpoint_reserved,
    .xFileControl = rhx_checkpoint_control, .xSectorSize = rhx_checkpoint_sector,
    .xDeviceCharacteristics = rhx_checkpoint_characteristics
};

static int rhx_checkpoint_open(sqlite3_vfs *vfs, const char *name, sqlite3_file *file,
                                int flags, int *out_flags) {
    RhxCheckpoint *session = (RhxCheckpoint *)vfs->pAppData;
    RhxCheckpointFile *bound = (RhxCheckpointFile *)file;
    const int permitted = SQLITE_OPEN_READWRITE | SQLITE_OPEN_MAIN_DB |
        SQLITE_OPEN_PRIVATECACHE | SQLITE_OPEN_FULLMUTEX;
    memset(bound, 0, sizeof(*bound));
    if (session->opened || name == NULL || strcmp(name, RHX_CHECKPOINT_MAIN) != 0 ||
        (flags & (SQLITE_OPEN_READWRITE | SQLITE_OPEN_MAIN_DB)) !=
            (SQLITE_OPEN_READWRITE | SQLITE_OPEN_MAIN_DB) || (flags & ~permitted) != 0)
        return SQLITE_CANTOPEN;
    session->opened = 1;
    bound->session = session;
    bound->file.pMethods = &rhx_checkpoint_io;
    if (out_flags != NULL) *out_flags = SQLITE_OPEN_READWRITE;
    return SQLITE_OK;
}
static int rhx_checkpoint_delete(sqlite3_vfs *vfs, const char *name, int sync_dir) {
    (void)vfs; (void)name; (void)sync_dir;
    return SQLITE_IOERR_DELETE;
}
static int rhx_checkpoint_access(sqlite3_vfs *vfs, const char *name, int flags, int *exists) {
    (void)vfs;
    *exists = 0;
    if (name == NULL || (flags != SQLITE_ACCESS_EXISTS && flags != SQLITE_ACCESS_READ &&
                         flags != SQLITE_ACCESS_READWRITE)) return SQLITE_IOERR_ACCESS;
    if (strcmp(name, RHX_CHECKPOINT_MAIN) == 0) { *exists = 1; return SQLITE_OK; }
    if (strcmp(name, RHX_CHECKPOINT_MAIN "-journal") == 0 ||
        strcmp(name, RHX_CHECKPOINT_MAIN "-wal") == 0 ||
        strcmp(name, RHX_CHECKPOINT_MAIN "-shm") == 0) return SQLITE_OK;
    return SQLITE_IOERR_ACCESS;
}
static int rhx_checkpoint_path(sqlite3_vfs *vfs, const char *name, int size, char *output) {
    (void)vfs;
    if (name == NULL || strcmp(name, RHX_CHECKPOINT_MAIN) != 0 ||
        size <= (int)strlen(RHX_CHECKPOINT_MAIN)) return SQLITE_CANTOPEN;
    memcpy(output, RHX_CHECKPOINT_MAIN, sizeof(RHX_CHECKPOINT_MAIN));
    return SQLITE_OK;
}
static int rhx_checkpoint_random(sqlite3_vfs *vfs, int count, char *output) {
    sqlite3_vfs *base = ((RhxCheckpoint *)vfs->pAppData)->base;
    return base->xRandomness(base, count, output);
}
static int rhx_checkpoint_sleep(sqlite3_vfs *vfs, int microseconds) {
    sqlite3_vfs *base = ((RhxCheckpoint *)vfs->pAppData)->base;
    return base->xSleep(base, microseconds);
}
static int rhx_checkpoint_time(sqlite3_vfs *vfs, double *time) {
    sqlite3_vfs *base = ((RhxCheckpoint *)vfs->pAppData)->base;
    return base->xCurrentTime(base, time);
}

static int rhx_checkpoint_identity(int fd, dev_t device, ino_t inode, int empty) {
    struct stat entry;
    int flags = fcntl(fd, F_GETFL);
    return flags >= 0 && (flags & O_ACCMODE) == O_RDWR && !(flags & O_APPEND) &&
        fstat(fd, &entry) == 0 && S_ISREG(entry.st_mode) && entry.st_nlink == 1 &&
        entry.st_dev == device && entry.st_ino == inode && (!empty || entry.st_size == 0);
}

static int rhx_checkpoint_dispose(RhxShared *shared) {
    RhxCheckpoint *session = shared->checkpoint;
    int result = SQLITE_OK, closed;
    if (session == NULL) return SQLITE_OK;
    if (session->backup != NULL) {
        result = sqlite3_backup_finish(session->backup);
        session->backup = NULL;
    }
    if (session->destination != NULL) {
        /* Every setup statement is finalized before init. No destination
         * handle escapes, so no outstanding statement can outlive this close. */
        closed = sqlite3_close(session->destination);
        if (closed != SQLITE_OK) { session->poisoned = 1; return closed; }
        session->destination = NULL;
    }
    if (session->registered) sqlite3_vfs_unregister(&session->vfs);
    if (session->stage_fd >= 0 && close(session->stage_fd) != 0 && result == SQLITE_OK) result = SQLITE_IOERR_CLOSE;
    if (session->digest_fd >= 0 && close(session->digest_fd) != 0 && result == SQLITE_OK) result = SQLITE_IOERR_CLOSE;
    sqlite3_free(session);
    shared->checkpoint = NULL;
    return result;
}

static int rhx_checkpoint_read_transaction(sqlite3 *source) {
    /* Guard the new tail field before reading its API-table slot. Older
     * runtimes retain all existing native operations, but not this feature. */
    return sqlite3_libversion_number() >= 3034000 && sqlite3_api->txn_state != NULL &&
        !sqlite3_get_autocommit(source) && sqlite3_txn_state(source, "main") == SQLITE_TXN_READ;
}

/* A live audit pins one normal read transaction. Unlike a checkpoint
 * source, an audit fork must never have a writable main connection. */
int rx_lineage_read_transaction(void *db) {
    sqlite3 *source = (sqlite3 *)db;
    return source && sqlite3_db_readonly(source, "main") == 1 &&
        rhx_checkpoint_read_transaction(source);
}

static int rhx_checkpoint_setup_destination(RhxCheckpoint *session) {
    sqlite3_stmt *statement = NULL;
    int result, ended;
    result = sqlite3_exec(session->destination,
        "PRAGMA temp_store=MEMORY;PRAGMA synchronous=FULL;PRAGMA mmap_size=0;"
        "PRAGMA locking_mode=EXCLUSIVE", NULL, NULL, NULL);
    if (result != SQLITE_OK) return result;
    result = sqlite3_prepare_v2(session->destination, "PRAGMA journal_mode=OFF", -1, &statement, NULL);
    if (result == SQLITE_OK) {
        result = sqlite3_step(statement);
        if (result == SQLITE_ROW) {
            const unsigned char *mode = sqlite3_column_text(statement, 0);
            result = mode != NULL && strcmp((const char *)mode, "off") == 0 ? SQLITE_OK : SQLITE_ERROR;
        } else if (result == SQLITE_DONE) result = SQLITE_ERROR;
    }
    ended = sqlite3_finalize(statement);
    return result == SQLITE_OK ? ended : result;
}

static int rhx_checkpoint_begin(RhxShared *shared, const sqlite3_int64 *args) {
    RhxCheckpoint *session;
    unsigned char zero[RHX_CHECKPOINT_BLOCK] = {0};
    int result;
    if (shared->checkpoint != NULL || !rhx_checkpoint_read_transaction(shared->db)) return SQLITE_MISUSE;
    if (args[0] < 0 || args[0] > INT_MAX || args[1] < 0 || args[1] > INT_MAX ||
        args[2] < 0 || args[3] < 0 || args[4] < 0 || args[5] < 0 ||
        (uint64_t)(dev_t)args[2] != (uint64_t)args[2] || (uint64_t)(ino_t)args[3] != (uint64_t)args[3] ||
        (uint64_t)(dev_t)args[4] != (uint64_t)args[4] || (uint64_t)(ino_t)args[5] != (uint64_t)args[5] ||
        (args[2] == args[4] && args[3] == args[5])) return SQLITE_MISUSE;
    session = (RhxCheckpoint *)sqlite3_malloc64(sizeof(*session));
    if (session == NULL) return SQLITE_NOMEM;
    memset(session, 0, sizeof(*session));
    session->stage_fd = session->digest_fd = -1;
    session->stage_device = (dev_t)args[2]; session->stage_inode = (ino_t)args[3];
    session->digest_device = (dev_t)args[4]; session->digest_inode = (ino_t)args[5];
    shared->checkpoint = session;
    session->stage_fd = fcntl((int)args[0], F_DUPFD_CLOEXEC, 0);
    session->digest_fd = fcntl((int)args[1], F_DUPFD_CLOEXEC, 0);
    result = SQLITE_CANTOPEN;
    if (session->stage_fd < 0 || session->digest_fd < 0 ||
        !rhx_checkpoint_identity(session->stage_fd, session->stage_device, session->stage_inode, 1) ||
        !rhx_checkpoint_identity(session->digest_fd, session->digest_device, session->digest_inode, 1)) goto failed;
    if (!rhx_checkpoint_block_sha256(zero, session->zero_digest)) { result = SQLITE_ERROR; goto failed; }
    session->base = sqlite3_vfs_find(NULL);
    if (session->base == NULL || session->base->xRandomness == NULL ||
        session->base->xSleep == NULL || session->base->xCurrentTime == NULL) goto failed;
    sqlite3_snprintf(sizeof(session->vfs_name), session->vfs_name, "rhx-checkpoint-fd-%p", (void *)session);
    if (sqlite3_vfs_find(session->vfs_name) != NULL) goto failed;
    session->vfs.iVersion = 1;
    session->vfs.szOsFile = sizeof(RhxCheckpointFile);
    session->vfs.mxPathname = 64;
    session->vfs.zName = session->vfs_name;
    session->vfs.pAppData = session;
    session->vfs.xOpen = rhx_checkpoint_open;
    session->vfs.xDelete = rhx_checkpoint_delete;
    session->vfs.xAccess = rhx_checkpoint_access;
    session->vfs.xFullPathname = rhx_checkpoint_path;
    session->vfs.xRandomness = rhx_checkpoint_random;
    session->vfs.xSleep = rhx_checkpoint_sleep;
    session->vfs.xCurrentTime = rhx_checkpoint_time;
    result = sqlite3_vfs_register(&session->vfs, 0);
    if (result != SQLITE_OK) goto failed;
    session->registered = 1;
    result = sqlite3_open_v2(RHX_CHECKPOINT_MAIN, &session->destination,
        SQLITE_OPEN_READWRITE | SQLITE_OPEN_PRIVATECACHE | SQLITE_OPEN_FULLMUTEX, session->vfs_name);
    if (result != SQLITE_OK) goto failed;
    result = rhx_checkpoint_setup_destination(session);
    if (result != SQLITE_OK) goto failed;
    session->backup = sqlite3_backup_init(session->destination, "main", shared->db, "main");
    if (session->backup == NULL) {
        result = sqlite3_errcode(session->destination);
        if (result == SQLITE_OK) result = SQLITE_ERROR;
        goto failed;
    }
    return SQLITE_OK;
failed:
    rhx_checkpoint_dispose(shared);
    return result;
}

static void rhx_checkpoint_error(sqlite3_context *context, const char *operation, int result) {
    char message[160];
    sqlite3_snprintf(sizeof(message), message,
        "native checkpoint %s failed (%d); unfinished stage is not publishable", operation, result);
    sqlite3_result_error(context, message, -1);
    sqlite3_result_error_code(context, result == SQLITE_OK ? SQLITE_ERROR : result);
}

static void rhx_checkpoint_callback(sqlite3_context *context, int argc, sqlite3_value **values) {
    RhxRegistration *registration = (RhxRegistration *)sqlite3_user_data(context);
    RhxShared *shared;
    RhxCheckpoint *session;
    sqlite3_int64 args[6] = {0}, bytes, records;
    sqlite3_int64 xwrite_calls, xwrite_bytes, stage_pwrite_calls;
    sqlite3_int64 digest_pwrite_calls, digest_pwrite_bytes;
    int index, result, done, remaining, pagecount;
    char output[1024];
    if (registration == NULL || registration->shared == NULL ||
        registration->shared->db != sqlite3_context_db_handle(context) ||
        !registration->shared->ready || argc != registration->arity || argc < 0 || argc > 6) {
        sqlite3_result_error(context, "native checkpoint callback binding differs", -1); return;
    }
    shared = registration->shared;
    for (index = 0; index < argc; ++index) {
        if (sqlite3_value_type(values[index]) != SQLITE_INTEGER) {
            sqlite3_result_error(context, "native checkpoint arguments must be integers", -1); return;
        }
        args[index] = sqlite3_value_int64(values[index]);
    }
    if (registration->operation == 101) {
        result = rhx_checkpoint_begin(shared, args);
        if (result != SQLITE_OK) { rhx_checkpoint_error(context, "begin", result); return; }
        sqlite3_result_text(context, "{\"active\":true,\"done\":false}", -1, SQLITE_STATIC); return;
    }
    if (registration->operation == 104) {
        result = rhx_checkpoint_dispose(shared);
        if (result != SQLITE_OK) { rhx_checkpoint_error(context, "abort", result); return; }
        sqlite3_result_text(context, "{\"aborted\":true}", -1, SQLITE_STATIC); return;
    }
    session = shared->checkpoint;
    if (session == NULL || session->poisoned ||
        !rhx_checkpoint_identity(session->stage_fd, session->stage_device, session->stage_inode, 0) ||
        !rhx_checkpoint_identity(session->digest_fd, session->digest_device, session->digest_inode, 0) ||
        !rhx_checkpoint_read_transaction(shared->db)) {
        if (session != NULL) session->poisoned = 1;
        rhx_checkpoint_error(context, "source/FD state", SQLITE_MISUSE); return;
    }
    if (registration->operation == 102) {
        if (session->done || session->backup == NULL || args[0] < 1 || args[0] > RHX_CHECKPOINT_MAX_PAGES) {
            rhx_checkpoint_error(context, "step bounds/state", SQLITE_MISUSE); return;
        }
        result = sqlite3_backup_step(session->backup, (int)args[0]);
        session->remaining = sqlite3_backup_remaining(session->backup);
        session->pagecount = sqlite3_backup_pagecount(session->backup);
        if (result != SQLITE_OK && result != SQLITE_DONE) {
            session->poisoned = 1;
            rhx_checkpoint_error(context, "step", result); return;
        }
        session->done = result == SQLITE_DONE;
        sqlite3_snprintf(sizeof(output), output, "{\"done\":%s,\"remaining\":%d,\"pagecount\":%d}",
            session->done ? "true" : "false", session->remaining, session->pagecount);
        sqlite3_result_text(context, output, -1, SQLITE_TRANSIENT); return;
    }
    if (registration->operation != 103 || !session->done || session->backup == NULL) {
        rhx_checkpoint_error(context, "finish before DONE", SQLITE_MISUSE); return;
    }
    /* Finish alone can report OK for an incomplete copy; DONE above is required.
     * No destination SQLite API was called between backup_init and this finish. */
    result = sqlite3_backup_finish(session->backup);
    session->backup = NULL;
    if (result == SQLITE_OK) {
        /* Close before the deliberate header adjustment so a later pager close
         * cannot overwrite its witness. No query is made against a WAL header. */
        result = sqlite3_close(session->destination);
        if (result == SQLITE_OK) session->destination = NULL;
    }
    if (result == SQLITE_OK) {
        unsigned char header[100], versions[2] = {1, 1};
        RhxCheckpointFile file;
        memset(&file, 0, sizeof(file)); file.session = session;
        if (session->bytes < 100) result = SQLITE_CORRUPT;
        else result = rhx_checkpoint_read((sqlite3_file *)&file, header, sizeof(header), 0);
        if (result == SQLITE_OK && (memcmp(header, "SQLite format 3\000", 16) != 0 ||
            !((header[18] == 1 && header[19] == 1) || (header[18] == 2 && header[19] == 2)))) result = SQLITE_CORRUPT;
        if (result == SQLITE_OK) result = rhx_checkpoint_write((sqlite3_file *)&file, versions, 2, 18);
        if (result == SQLITE_OK) result = rhx_checkpoint_flush(session);
    }
    bytes = session->bytes; records = session->records;
    xwrite_calls = session->xwrite_calls; xwrite_bytes = session->xwrite_bytes;
    stage_pwrite_calls = session->stage_pwrite_calls;
    digest_pwrite_calls = session->digest_pwrite_calls; digest_pwrite_bytes = session->digest_pwrite_bytes;
    done = session->done; remaining = session->remaining; pagecount = session->pagecount;
    if (result != SQLITE_OK) session->poisoned = 1;
    {
        int disposed = rhx_checkpoint_dispose(shared);
        if (result == SQLITE_OK) result = disposed;
    }
    if (result != SQLITE_OK) { rhx_checkpoint_error(context, "finish", result); return; }
    sqlite3_snprintf(sizeof(output), output,
        "{\"completed\":true,\"done\":%s,\"remaining\":%d,\"pagecount\":%d,\"bytes\":%lld,"
        "\"block_size\":4096,\"witness_record_bytes\":40,\"block_count\":%lld,\"witness_size\":%lld,"
        "\"xwrite_calls\":%lld,\"xwrite_bytes\":%lld,\"stage_pwrite_calls\":%lld,"
        "\"digest_pwrite_calls\":%lld,\"digest_pwrite_bytes\":%lld}",
        done ? "true" : "false", remaining, pagecount, bytes, records, records * RHX_CHECKPOINT_RECORD,
        xwrite_calls, xwrite_bytes, stage_pwrite_calls, digest_pwrite_calls, digest_pwrite_bytes);
    sqlite3_result_text(context, output, -1, SQLITE_TRANSIENT);
}
#else
/* This new Linux FD capability does not alter pre-existing Windows paths or
 * raise the extension-wide 3.31 minimum for unrelated native operations. */
static int rhx_checkpoint_dispose(RhxShared *shared) { (void)shared; return SQLITE_OK; }
static void rhx_checkpoint_callback(sqlite3_context *context, int argc, sqlite3_value **values) {
    (void)argc; (void)values;
    sqlite3_result_error(context, "native checkpoint FD backup requires Linux and SQLite 3.34+ headers/runtime", -1);
}
#endif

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
/* Read-only connection-wide observations. Leave unsupported counts absent.
 * Never reset SQLite's counters or change its cache settings. */
int rx_cache_snapshot(void *db, int *hits, int *misses, int *used) {
#if defined(SQLITE_DBSTATUS_CACHE_HIT) && defined(SQLITE_DBSTATUS_CACHE_MISS) && defined(SQLITE_DBSTATUS_CACHE_USED)
    int highwater = 0;
    sqlite3 *conn = (sqlite3 *)db;
    return sqlite3_db_status(conn, SQLITE_DBSTATUS_CACHE_HIT, hits, &highwater, 0) == SQLITE_OK
        && sqlite3_db_status(conn, SQLITE_DBSTATUS_CACHE_MISS, misses, &highwater, 0) == SQLITE_OK
        && sqlite3_db_status(conn, SQLITE_DBSTATUS_CACHE_USED, used, &highwater, 0) == SQLITE_OK;
#else
    (void)db; (void)hits; (void)misses; (void)used;
    return 0;
#endif
}
int rx_cache_write_pages(void *db) {
    int current = 0, highwater = 0;
#ifdef SQLITE_DBSTATUS_CACHE_WRITE
    if (sqlite3_db_status((sqlite3 *)db, SQLITE_DBSTATUS_CACHE_WRITE,
                         &current, &highwater, 0) == SQLITE_OK)
        return current;
#endif
    return -1;
}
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
