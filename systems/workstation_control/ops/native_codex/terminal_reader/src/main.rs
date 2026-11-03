//! Read an exact, frozen canonical rollout through the pinned native decoder.
//! No App Server, account, SQLite, history materialization, or source writes.
use codex_protocol::models::{FunctionCallOutputBody, FunctionCallOutputContentItem, FunctionCallOutputPayload, ResponseItem};
use codex_protocol::ToolName;
use codex_rollout::{RolloutItem, decode_rollout_line, rollout_id_from_path};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json, value::RawValue};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs::{self, File, OpenOptions};
use std::io::{self, BufRead, BufReader, Read, Write};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Component, Path, PathBuf};

const SCHEMA: &str = "workstation_control.rh_native_terminal_evidence.v1";
const MISSING_CELL_CONSTRUCTOR_SHA256: &str = "c598800fa2b41fe53894ccbe29236d44c7752dbfecbe256efbbcaff4b0ba64d5";
const PROMPT_CELL_DECORATOR_SHA256: &str = "62f29dfc07355ac04a91e34c3a13f1426746d9c2ff0bb55c322ec74a57a547f1";
const MAX_EXTENT: u64 = 128 * 1024 * 1024;
const MAX_LINE: usize = 8 * 1024 * 1024;
const MAX_RETAINED: usize = 32 * 1024 * 1024;
type Checked<T> = Result<T, &'static str>;

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Request {
    schema_version: u8,
    canonical_path: PathBuf,
    expected_device: u64,
    expected_inode: u64,
    expected_uid: u32,
    expected_mtime_ns: u64,
    extent_bytes: u64,
    expected_rollout_id: String,
    thread_id: String,
    original_turn_id: String,
    original_call_id: String,
    cell_id: String,
    expected_terminal_item_id: Option<String>,
    evidence_path: PathBuf,
}
#[derive(Serialize)]
struct Record {
    kind: &'static str,
    byte_offset: u64,
    end_byte_offset: u64,
    ordinal: u64,
    sha256: String,
    raw_line: String,
}
#[derive(Serialize)]
struct Terminal {
    origin: &'static str,
    turn_id: String,
    call_id: String,
    item_id: String,
    outcome: &'static str,
    native_source: &'static str,
    status_provenance: &'static str,
    identity_basis: &'static str,
    runtime_cell_id: Option<String>,
    prompt_originating_call_id: Option<String>,
    record_index: usize,
}
#[derive(Serialize)]
struct TerminalOutput {
    bytes: usize,
    sha256: String,
    raw_json: String,
    scope: &'static str,
}
#[derive(Deserialize)]
struct RawRecord<'a> {
    #[serde(borrow)]
    payload: &'a RawValue,
}
#[derive(Deserialize)]
struct RawOutput<'a> {
    #[serde(borrow)]
    output: &'a RawValue,
}
#[derive(Debug, PartialEq)]
enum OutputStatus {
    Yielded(String),
    Terminal(&'static str),
}
struct Scan {
    records: Vec<Record>,
    terminal: Option<Terminal>,
    terminal_output: Option<TerminalOutput>,
    original_seen: bool,
    original_output_seen: bool,
    yielded_cell: Option<String>,
    unresolved_terminal_reason: Option<&'static str>,
    other_exec_calls: BTreeMap<String, String>,
    wait_calls: BTreeMap<String, String>,
    seen_outputs: BTreeMap<String, String>,
    records_scanned: u64,
    first_ordinal: Option<u64>,
    last_ordinal: Option<u64>,
    source_sha256: String,
}
fn hash(raw: &[u8]) -> String {
    format!("{:x}", Sha256::digest(raw))
}
fn require(condition: bool, code: &'static str) -> Checked<()> {
    if condition { Ok(()) } else { Err(code) }
}
fn physical(path: &Path) -> Checked<()> {
    require(path.is_absolute() && !path.components().any(|c| matches!(c, Component::ParentDir | Component::CurDir)), "path_not_absolute_normalized")?;
    require(fs::canonicalize(path).map_err(|_| "path_unavailable")? == path, "path_redirected")
}
fn nanos(meta: &fs::Metadata) -> Checked<u64> {
    let seconds = u64::try_from(meta.mtime()).map_err(|_| "source_time_invalid")?;
    let sub = u64::try_from(meta.mtime_nsec()).map_err(|_| "source_time_invalid")?;
    seconds.checked_mul(1_000_000_000).and_then(|v| v.checked_add(sub)).ok_or("source_time_invalid")
}
fn request_valid(r: &Request) -> Checked<()> {
    require(r.schema_version == 1 && r.extent_bytes > 0 && r.extent_bytes <= MAX_EXTENT, "request_bound_invalid")?;
    for id in [&r.thread_id, &r.original_turn_id, &r.original_call_id, &r.cell_id, &r.expected_rollout_id] {
        require(!id.is_empty() && id.len() <= 256 && !id.chars().any(char::is_control), "request_identity_invalid")?;
    }
    if let Some(id) = &r.expected_terminal_item_id {
        require(!id.is_empty() && id.len() <= 256 && !id.chars().any(char::is_control), "request_identity_invalid")?;
    }
    require(r.canonical_path.extension().and_then(|v| v.to_str()) == Some("jsonl"), "plain_canonical_source_required")?;
    physical(&r.canonical_path)?;
    require(rollout_id_from_path(&r.canonical_path).map(|id| id.to_string()) == Some(r.expected_rollout_id.clone()), "rollout_identity_mismatch")?;
    let parent = r.evidence_path.parent().ok_or("evidence_parent_invalid")?;
    physical(parent)?;
    require(r.evidence_path.is_absolute() && r.evidence_path.file_name().is_some()
        && !r.evidence_path.components().any(|c| matches!(c, Component::ParentDir | Component::CurDir)), "evidence_path_invalid")?;
    let meta = fs::metadata(parent).map_err(|_| "evidence_parent_unavailable")?;
    require(meta.uid() == unsafe { libc::geteuid() } && meta.permissions().mode() & 0o022 == 0, "evidence_parent_custody")?;
    require(!r.evidence_path.exists(), "evidence_already_exists")
}
fn output_status(output: &FunctionCallOutputPayload) -> Checked<OutputStatus> {
    // Native handle_runtime_response prepends this first item AFTER truncation.
    // Do not classify terminal-looking content anywhere else.
    let first = match &output.body {
        FunctionCallOutputBody::ContentItems(items) => match items.first() {
            Some(FunctionCallOutputContentItem::InputText { text }) => text.as_str(),
            _ => return Err("native_status_header_unavailable"),
        },
        FunctionCallOutputBody::Text(_) => return Err("native_status_header_structure_unavailable"),
    };
    let lines: Vec<_> = first.split('\n').collect();
    require(lines.len() == 4 && lines[2] == "Output:" && lines[3].is_empty(), "native_status_header_invalid")?;
    let seconds = lines[1].strip_prefix("Wall time ").and_then(|v| v.strip_suffix(" seconds")).ok_or("native_status_header_invalid")?;
    let (whole, tenths) = seconds.split_once('.').ok_or("native_status_header_invalid")?;
    require(!whole.is_empty() && whole.bytes().all(|v| v.is_ascii_digit())
        && tenths.len() == 1 && tenths.bytes().all(|v| v.is_ascii_digit()), "native_status_header_invalid")?;
    match lines[0] {
        "Script completed" => Ok(OutputStatus::Terminal("completed")),
        "Script failed" => Ok(OutputStatus::Terminal("failed")),
        "Script terminated" => Ok(OutputStatus::Terminal("terminated")),
        line => line.strip_prefix("Script running with cell ID ").filter(|v| !v.is_empty())
            .map(|v| OutputStatus::Yielded(v.to_owned())).ok_or("native_status_header_invalid"),
    }
}
fn prompt_originating_call(value: &Value) -> Checked<Option<&str>> {
    // attach_pending_to_prompt decorates a model-input COPY. Its metadata.cell_id
    // is cell.originating_call_id, not the numeric runtime CellId. Canonical
    // persisted output normally omits this field. Never infer runtime custody
    // from its name, absence, or the requested selector.
    match value.get("payload").and_then(|v| v.get("internal_chat_message_metadata_passthrough"))
        .and_then(|v| v.get("cell_id")) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(id)) if !id.is_empty() => Ok(Some(id)),
        _ => Err("native_prompt_originating_call_invalid"),
    }
}
fn raw_item_id(value: &Value) -> Checked<&str> {
    value.get("payload").and_then(|v| v.get("id")).and_then(Value::as_str).filter(|v| !v.is_empty()).ok_or("native_item_identity_missing")
}
fn default_namespace(name: &str, namespace: &Option<String>) -> bool {
    ToolName { name: name.to_owned(), namespace: namespace.clone() }.is_default_namespace()
}
fn exact_missing_cell_body(output: &FunctionCallOutputPayload, cell: &str) -> bool {
    // Pinned service::missing_cell_response has empty content and this error.
    // Formatter appends that error before truncation. A different/truncated
    // failed body is NOT enough evidence to infer the lost WaitOutcome tag.
    matches!(&output.body, FunctionCallOutputBody::ContentItems(items)
        if items.len() == 2 && matches!(&items[1], FunctionCallOutputContentItem::InputText { text }
            if text == &format!("Script error:\nexec cell {cell} not found")))
}
impl Scan {
    fn new() -> Self {
        Self { records: vec![], terminal: None, terminal_output: None, original_seen: false,
            original_output_seen: false, yielded_cell: None, unresolved_terminal_reason: None,
            other_exec_calls: BTreeMap::new(), wait_calls: BTreeMap::new(),
            seen_outputs: BTreeMap::new(), records_scanned: 0, first_ordinal: None,
            last_ordinal: None, source_sha256: String::new() }
    }
    fn keep(&mut self, kind: &'static str, start: u64, end: u64, ordinal: u64, raw: &str) -> Checked<usize> {
        require(self.records.len() < 512 && self.records.iter().map(|r| r.raw_line.len()).sum::<usize>() + raw.len() <= MAX_RETAINED, "selected_record_bound")?;
        let index = self.records.len();
        self.records.push(Record { kind, byte_offset: start, end_byte_offset: end, ordinal, sha256: hash(raw.as_bytes()), raw_line: raw.to_owned() });
        Ok(index)
    }
    fn response(&mut self, r: &Request, item: &ResponseItem, value: &Value, raw: &str, start: u64, end: u64, ordinal: u64) -> Checked<()> {
        match item {
            ResponseItem::CustomToolCall { call_id, name, namespace, .. } if call_id == &r.original_call_id => {
                require(!self.original_seen && name == "exec" && default_namespace(name, namespace) && item.turn_id() == Some(r.original_turn_id.as_str()), "original_execute_identity_conflict")?;
                self.original_seen = true;
                self.keep("execute_call", start, end, ordinal, raw)?;
            }
            ResponseItem::CustomToolCallOutput { call_id, output, name, .. } if call_id == &r.original_call_id => {
                require(self.original_seen && !self.original_output_seen && item.turn_id() == Some(r.original_turn_id.as_str())
                    && name.as_deref().is_none_or(|v| v == "exec"), "original_output_identity_conflict")?;
                self.original_output_seen = true;
                self.accept_output(r, item, value, raw, start, end, ordinal, call_id, output, true)?;
            }
            ResponseItem::CustomToolCall { call_id, name, namespace, .. } if self.original_seen && self.terminal.is_none() && name == "exec" && default_namespace(name, namespace) => {
                require(self.other_exec_calls.insert(call_id.clone(), item.turn_id().unwrap_or_default().to_owned()).is_none(), "competing_execute_identity_conflict")?;
            }
            ResponseItem::CustomToolCallOutput { call_id, output, .. } if self.terminal.is_none() && self.other_exec_calls.contains_key(call_id) => {
                require(prompt_originating_call(value)?.is_none_or(|origin| origin == call_id), "competing_execute_prompt_origin_conflict")?;
                let selected_cell = matches!(output_status(output), Ok(OutputStatus::Yielded(cell)) if cell == r.cell_id);
                require(!selected_cell, "native_cell_reused_by_other_execute")?;
            }
            ResponseItem::FunctionCall { call_id, name, namespace, arguments, .. } if self.yielded_cell.is_some() && self.terminal.is_none() && name == "wait" && default_namespace(name, namespace) => {
                let args: Value = serde_json::from_str(arguments).map_err(|_| "wait_arguments_invalid")?;
                if args.get("cell_id").and_then(Value::as_str) != self.yielded_cell.as_deref() { return Ok(()); }
                require(!self.wait_calls.contains_key(call_id), "wait_call_identity_conflict")?;
                let turn = item.turn_id().ok_or("wait_turn_identity_missing")?;
                self.wait_calls.insert(call_id.clone(), turn.to_owned());
                self.keep("wait_call", start, end, ordinal, raw)?;
            }
            ResponseItem::FunctionCallOutput { call_id: Some(call_id), output, name, namespace, .. } if self.wait_calls.contains_key(call_id) => {
                require(item.turn_id() == self.wait_calls.get(call_id).map(String::as_str)
                    && name.as_deref().is_none_or(|v| v == "wait") && default_namespace("wait", namespace), "wait_output_identity_conflict")?;
                require(!self.seen_outputs.contains_key(call_id), "duplicate_selected_wait_output")?;
                if self.terminal.is_some() { return Ok(()); }
                self.accept_output(r, item, value, raw, start, end, ordinal, call_id, output, false)?;
            }
            _ => {}
        }
        Ok(())
    }
    #[allow(clippy::too_many_arguments)]
    fn accept_output(&mut self, r: &Request, item: &ResponseItem, value: &Value, raw: &str, start: u64, end: u64,
        ordinal: u64, call_id: &str, output: &FunctionCallOutputPayload, original: bool) -> Checked<()> {
        let item_id = raw_item_id(value)?;
        require(!self.seen_outputs.contains_key(call_id), "duplicate_original_output")?;
        require(!self.seen_outputs.values().any(|seen| seen == item_id), "duplicate_selected_output_item")?;
        self.seen_outputs.insert(call_id.to_owned(), item_id.to_owned());
        let prompt_origin = prompt_originating_call(value)?;
        require(prompt_origin.is_none_or(|call| call == r.original_call_id), "native_prompt_originating_call_conflict")?;
        let status = output_status(output)?;
        let index = self.keep(if original { "execute_output" } else { "wait_output" }, start, end, ordinal, raw)?;
        match status {
            OutputStatus::Yielded(cell) => {
                require(cell == r.cell_id, "yielded_cell_identity_conflict")?;
                self.yielded_cell = Some(cell);
            }
            OutputStatus::Terminal(outcome) => {
                if !original && outcome == "failed" {
                    self.unresolved_terminal_reason = Some(if exact_missing_cell_body(output, &r.cell_id) {
                        "wait_failed_body_matches_synthetic_missing_cell"
                    } else {
                        "failed_wait_live_source_not_established"
                    });
                    return Ok(());
                }
                // Pinned MissingCell always has error_text Some and therefore
                // always formats Script failed. Completed/terminated cannot be
                // that constructor, even if their body was truncated away.
                let runtime_cell_id = if original { None } else {
                    Some(self.yielded_cell.clone().ok_or("native_yield_cell_unestablished")?)
                };
                require(r.expected_terminal_item_id.as_deref().is_none_or(|id| id == item_id), "terminal_item_identity_mismatch")?;
                let record: RawRecord<'_> = serde_json::from_str(raw).map_err(|_| "canonical_raw_record_invalid")?;
                let payload: RawOutput<'_> = serde_json::from_str(record.payload.get()).map_err(|_| "canonical_raw_output_invalid")?;
                let output_raw = payload.output.get();
                self.terminal_output = Some(TerminalOutput { bytes: output_raw.len(), sha256: hash(output_raw.as_bytes()),
                    raw_json: output_raw.to_owned(), scope: "canonical_model_visible_result" });
                self.unresolved_terminal_reason = None;
                self.terminal = Some(Terminal { origin: if original { "original_execute" } else { "wait_for_original_execute" }, turn_id: item.turn_id().unwrap().to_owned(),
                    call_id: call_id.to_owned(), item_id: item_id.to_owned(), outcome,
                    native_source: if original { "original_execute" } else { "live_cell" },
                    status_provenance: if original { "native_execute_response" } else { "native_wait_live_response" },
                    identity_basis: if original { "original_execute_call" } else { "native_yield_wait_chain" },
                    runtime_cell_id, prompt_originating_call_id: prompt_origin.map(str::to_owned), record_index: index });
            }
        }
        Ok(())
    }
}
fn scan<R: BufRead>(mut input: R, r: &Request) -> Checked<Scan> {
    let mut result = Scan::new();
    let mut offset = 0u64;
    let mut digest = Sha256::new();
    while offset < r.extent_bytes {
        let start = offset;
        let mut bytes = Vec::new();
        input.by_ref().take((MAX_LINE + 1) as u64).read_until(b'\n', &mut bytes).map_err(|_| "canonical_read_failed")?;
        require(!bytes.is_empty() && bytes.len() <= MAX_LINE && bytes.last() == Some(&b'\n'), "canonical_record_incomplete_or_oversized")?;
        offset = offset.checked_add(bytes.len() as u64).ok_or("canonical_extent_overflow")?;
        require(offset <= r.extent_bytes, "canonical_extent_not_record_boundary")?;
        digest.update(&bytes);
        let raw = std::str::from_utf8(&bytes).map_err(|_| "canonical_utf8_invalid")?;
        let value: Value = serde_json::from_str(raw).map_err(|_| "canonical_json_invalid")?;
        let decoded = decode_rollout_line(value.clone()).map_err(|_| "canonical_native_decode_failed")?;
        let ordinal = decoded.ordinal.ok_or("canonical_ordinal_missing")?;
        if let Some(previous) = result.last_ordinal {
            require(previous.checked_add(1) == Some(ordinal), "canonical_ordinal_gap_or_reorder")?;
        }
        result.first_ordinal.get_or_insert(ordinal);
        result.last_ordinal = Some(ordinal);
        result.records_scanned += 1;
        require(result.records_scanned <= 200_000, "canonical_record_count_bound")?;
        if result.records_scanned == 1 {
            let RolloutItem::SessionMeta(meta) = &decoded.item else { return Err("canonical_session_header_missing"); };
            require(meta.meta.id.to_string() == r.thread_id && meta.meta.cli_version == "0.153.4", "canonical_session_identity_mismatch")?;
        } else {
            require(!matches!(&decoded.item, RolloutItem::SessionMeta(_)), "canonical_duplicate_session_header")?;
        }
        if let RolloutItem::ResponseItem(envelope) = decoded.item {
            result.response(r, &envelope.item, &value, raw, start, offset, ordinal)?;
        }
    }
    require(offset == r.extent_bytes, "canonical_extent_incomplete")?;
    result.source_sha256 = format!("{:x}", digest.finalize());
    Ok(result)
}
fn run(r: Request) -> Checked<Value> {
    request_valid(&r)?;
    let mut source = OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC)
        .open(&r.canonical_path).map_err(|_| "canonical_open_failed")?;
    let before = source.metadata().map_err(|_| "canonical_metadata_failed")?;
    require(before.is_file() && before.nlink() == 1 && before.dev() == r.expected_device
        && before.ino() == r.expected_inode && before.uid() == r.expected_uid
        && before.len() == r.extent_bytes && nanos(&before)? == r.expected_mtime_ns, "canonical_source_identity_changed")?;
    let result = scan(BufReader::new((&mut source).take(r.extent_bytes)), &r)?;
    let after = source.metadata().map_err(|_| "canonical_metadata_failed")?;
    require(before.dev() == after.dev() && before.ino() == after.ino() && before.len() == after.len()
        && nanos(&before)? == nanos(&after)?, "canonical_source_changed_during_read")?;
    let selection = json!({"thread_id":r.thread_id,"original_turn_id":r.original_turn_id,
        "original_call_id":r.original_call_id,"cell_id":r.cell_id,"expected_terminal_item_id":r.expected_terminal_item_id});
    let source_info = json!({"path":r.canonical_path,"device":before.dev(),"inode":before.ino(),"uid":before.uid(),
        "extent_bytes":r.extent_bytes,"mtime_ns":r.expected_mtime_ns.to_string(),"sha256":result.source_sha256,
        "rollout_id":r.expected_rollout_id,"first_ordinal":result.first_ordinal,"last_ordinal":result.last_ordinal});
    let status = if result.terminal.is_some() { "terminal_preserved" } else { "not_established" };
    let terminal = serde_json::to_value(&result.terminal).map_err(|_| "evidence_encoding_failed")?;
    let evidence = json!({"schema_version":SCHEMA,"status":status,"selection":selection,"source":source_info,
        "native_semantics":{"version":"0.153.4","missing_cell_constructor":"code-mode-runtime/src/service.rs::missing_cell_response",
            "missing_cell_source_sha256":MISSING_CELL_CONSTRUCTOR_SHA256,
            "prompt_cell_decorator_source_sha256":PROMPT_CELL_DECORATOR_SHA256,
            "cell_identity":"Prompt metadata.cell_id is originating exec call ID, not runtime CellId. Direct canonical results prove the original invocation; actual retained owner custody supplies runtime mapping.",
            "wait_live_classification":"Pinned actual missing constructor always formats Script failed; failed waits remain unproven."},
        "validation":{"session_meta_thread_match":true,"canonical_order_verified":true,"complete_extent":true,
            "records_scanned":result.records_scanned},
        "not_established_reason":result.unresolved_terminal_reason,
        "terminal":terminal,"terminal_output":result.terminal_output,"records":result.records,
        "qualifications":["Only this exact canonical file extent was examined; referenced or later history is outside scope.",
            "Requested selection.cell_id is not proof. A direct invocation terminal has no canonical runtime cell ID; its owning recovery operation must join actual retained native custody.",
            "Preserved output is the actual canonical model-visible result; native formatting may already have truncated runtime content.",
            "This is not a receipt for the Host poll, a native acknowledgement, or a scientific conclusion."]});
    let mut bytes = serde_json::to_vec(&evidence).map_err(|_| "evidence_encoding_failed")?;
    bytes.push(b'\n');
    let mut output = OpenOptions::new().write(true).create_new(true).mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC).open(&r.evidence_path).map_err(|_| "evidence_create_failed")?;
    output.write_all(&bytes).and_then(|_| output.sync_all()).map_err(|_| "evidence_write_incomplete")?;
    File::open(r.evidence_path.parent().unwrap()).and_then(|f| f.sync_all()).map_err(|_| "evidence_directory_sync_failed")?;
    Ok(json!({"schema_version":SCHEMA,"status":status,"selection":selection,"source":source_info,"terminal":terminal,
        "not_established_reason":result.unresolved_terminal_reason,
        "evidence":{"path":r.evidence_path,"bytes":bytes.len(),"sha256":hash(&bytes)},
        "qualification":"Complete selected canonical/model-visible output only. Direct invocation proof requires actual retained native custody for runtime-cell mapping; not untruncated runtime output or a Host poll receipt."}))
}
fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.as_slice() == ["--help"] || args.as_slice() == ["usage"] {
        println!("{}", json!({"tool":"rh-native-terminal-reader","schema_version":SCHEMA,
            "usage":"rh-native-terminal-reader < exact-request.json",
            "input":"JSON: schema_version=1, canonical_path, expected_device/inode/uid/mtime_ns, extent_bytes, expected_rollout_id, thread_id, original_turn_id, original_call_id, cell_id, expected_terminal_item_id(optional), evidence_path",
            "effects":"Read one exact plain canonical JSONL through native decoder; create one private evidence file. No App Server, account, SQLite or source mutation.",
            "bounds":{"extent_bytes":MAX_EXTENT,"line_bytes":MAX_LINE,"selected_record_bytes":MAX_RETAINED,"records":200000},
            "qualification":"Selected canonical model-visible output only. A direct result proves its original invocation, not the requested runtime cell; owner custody must supply that mapping. Failed wait provenance remains unknown."}));
        return;
    }
    if !args.is_empty() {
        println!("{}", json!({"ok":false,"code":"arguments_invalid"}));
        std::process::exit(2);
    }
    let result = (|| {
        let mut raw = Vec::new();
        io::stdin().take(131_073).read_to_end(&mut raw).map_err(|_| "request_read_failed")?;
        require(raw.len() <= 131_072, "request_too_large")?;
        let r: Request = serde_json::from_slice(&raw).map_err(|_| "request_invalid")?;
        run(r)
    })();
    match result {
        Ok(value) => println!("{value}"),
        Err(code) => { println!("{}", json!({"ok":false,"code":code})); std::process::exit(2); }
    }
}
#[cfg(test)]
mod tests;

