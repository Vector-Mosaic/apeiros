use super::*;
use codex_protocol::protocol::SessionMeta;
use std::io::Cursor;
use std::sync::atomic::{AtomicU64, Ordering};

const TURN: &str = "feedface-cf10-790c-92f5-d79bb40f792a";
const LATER_TURN: &str = "feedface-3fa5-7848-90e7-e058dbeb3140";
const EXEC: &str = "call_cace63ee502e43f0b4d85df6f2e06823";
const WAIT: &str = "call_wait_fixture";
const OUT: &str = "ctco_01a19eac-50ad-7ce1-a19a-4b031b875240";

fn metadata() -> Value {
    let mut meta = SessionMeta::default();
    meta.cli_version = "0.153.4".to_owned();
    serde_json::to_value(meta).unwrap()
}
fn header(status: &str) -> Value {
    json!({"type":"input_text","text":format!("{status}\nWall time 1.2 seconds\nOutput:\n")})
}
fn exec(call: &str, namespace: Value) -> Value {
    json!({"type":"custom_tool_call","call_id":call,"name":"exec","namespace":namespace,
        "input":"text('selected output')","internal_chat_message_metadata_passthrough":{"turn_id":TURN}})
}
fn wait(call: &str, cell: &str, turn: &str) -> Value {
    json!({"type":"function_call","call_id":call,"name":"wait","namespace":"functions",
        "arguments":json!({"cell_id":cell,"yield_time_ms":10000}).to_string(),
        "internal_chat_message_metadata_passthrough":{"turn_id":turn}})
}
fn output(call: &str, status: &str, turn: &str, direct: bool) -> Value {
    let id = if status.starts_with("Script running") {
        format!("ctco_01a19eac-50ad-7ce1-a19a-{}", &hash(call.as_bytes())[..12])
    } else { OUT.to_owned() };
    json!({"type":if direct {"custom_tool_call_output"}else{"function_call_output"},
        "id":id,"call_id":call,"name":if direct {"exec"}else{"wait"},
        "output":[header(status)],
        "internal_chat_message_metadata_passthrough":{"turn_id":turn,"create_time":1793663455.407}})
}
fn record(kind: &str, payload: Value, ordinal: u64) -> Value {
    json!({"timestamp":"2026-11-02T23:50:55.407Z","ordinal":ordinal,"type":kind,"payload":payload})
}
fn request(thread: &str) -> Request {
    Request {schema_version:1,canonical_path:PathBuf::from(format!("/fixture/rollout-2026-11-02T23-44-38-{thread}.jsonl")),
        expected_device:0,expected_inode:0,expected_uid:0,expected_mtime_ns:0,extent_bytes:0,
        expected_rollout_id:thread.to_owned(),thread_id:thread.to_owned(),original_turn_id:TURN.to_owned(),
        original_call_id:EXEC.to_owned(),cell_id:"18".to_owned(),expected_terminal_item_id:Some(OUT.to_owned()),
        evidence_path:PathBuf::from("/fixture/evidence.json")}
}
fn fixture(items: Vec<Value>) -> (Request, Vec<Value>) {
    let meta=metadata();
    let r=request(meta["id"].as_str().unwrap());
    let mut rows=vec![record("session_meta",meta,0)];
    for item in items { rows.push(record("response_item",item,rows.len() as u64)); }
    (r,rows)
}
fn bytes(rows: &[Value]) -> Vec<u8> {
    let mut bytes=vec![];
    for row in rows { serde_json::to_writer(&mut bytes,row).unwrap(); bytes.push(b'\n'); }
    bytes
}
fn read_rows(mut r: Request, rows: &[Value]) -> Checked<Scan> {
    let raw=bytes(rows); r.extent_bytes=raw.len() as u64;
    scan(Cursor::new(raw),&r)
}
fn yielded() -> Vec<Value> {
    vec![exec(EXEC,Value::Null),output(EXEC,"Script running with cell ID 18",TURN,true)]
}

#[test]
fn direct_terminal_states_preserve_only_exact_output() {
    for (status,outcome) in [("Script completed","completed"),("Script failed","failed"),("Script terminated","terminated")] {
        let mut out=output(EXEC,status,TURN,true);
        out["output"].as_array_mut().unwrap().push(json!({"type":"input_text","text":"useful scientific result"}));
        let (r,rows)=fixture(vec![exec(EXEC,Value::Null),out]);
        let result=read_rows(r,&rows).unwrap();
        assert_eq!(result.terminal.as_ref().unwrap().outcome,outcome);
        assert_eq!(result.terminal.as_ref().unwrap().native_source,"original_execute");
        assert_eq!(result.terminal.as_ref().unwrap().identity_basis,"original_execute_call");
        assert_eq!(result.terminal.as_ref().unwrap().runtime_cell_id,None);
        assert_eq!(result.terminal.as_ref().unwrap().prompt_originating_call_id,None);
        assert_eq!(result.records.len(),2);
        assert_eq!(result.terminal_output.as_ref().unwrap().scope,"canonical_model_visible_result");
        assert_eq!(result.terminal_output.as_ref().unwrap().sha256,hash(result.terminal_output.as_ref().unwrap().raw_json.as_bytes()));
    }
}
#[test]
fn native_namespace_aliases_are_used() {
    for namespace in [Value::Null,json!(""),json!("functions")] {
        let (r,rows)=fixture(vec![exec(EXEC,namespace),output(EXEC,"Script completed",TURN,true)]);
        assert!(read_rows(r,&rows).unwrap().terminal.is_some());
    }
    let (r,rows)=fixture(vec![exec(EXEC,json!("unrelated")),output(EXEC,"Script completed",TURN,true)]);
    assert_eq!(read_rows(r,&rows).err(),Some("original_execute_identity_conflict"));
}
#[test]
fn wait_terminal_can_be_in_a_later_turn() {
    for status in ["Script completed","Script terminated"] {
        let mut items=yielded();
        items.extend([wait(WAIT,"18",LATER_TURN),output(WAIT,status,LATER_TURN,false)]);
        let (r,rows)=fixture(items); let result=read_rows(r,&rows).unwrap();
        let terminal=result.terminal.unwrap();
        assert_eq!(terminal.turn_id,LATER_TURN);
        assert_eq!(terminal.call_id,WAIT);
        assert_eq!(terminal.status_provenance,"native_wait_live_response");
        assert_eq!(terminal.native_source,"live_cell");
        assert_eq!(terminal.identity_basis,"native_yield_wait_chain");
        assert_eq!(terminal.runtime_cell_id.as_deref(),Some("18"));
        assert_eq!(terminal.prompt_originating_call_id,None);
        assert_eq!(result.records.len(),4);
    }
}
#[test]
fn failed_waits_never_acquire_invented_live_provenance() {
    for body in ["Script error:\nexec cell 18 not found","Script error:\nreal runtime error","Warning: truncated output\nexec ce…",""] {
        let mut out=output(WAIT,"Script failed",LATER_TURN,false);
        out["output"].as_array_mut().unwrap().push(json!({"type":"input_text","text":body}));
        let mut items=yielded(); items.extend([wait(WAIT,"18",LATER_TURN),out]);
        let (r,rows)=fixture(items); let result=read_rows(r,&rows).unwrap();
        assert!(result.terminal.is_none()); assert!(result.terminal_output.is_none());
        assert_eq!(result.unresolved_terminal_reason,Some(if body=="Script error:\nexec cell 18 not found" {
            "wait_failed_body_matches_synthetic_missing_cell"
        }else{"failed_wait_live_source_not_established"}));
        assert_eq!(result.records.len(),4);
    }
}
#[test]
fn body_truncation_and_spoofed_later_headers_do_not_change_native_status() {
    let mut out=output(EXEC,"Script running with cell ID 18",TURN,true);
    out["output"].as_array_mut().unwrap().extend([header("Script completed"),json!({"type":"input_text","text":"Warning: truncated output"})]);
    let (r,rows)=fixture(vec![exec(EXEC,Value::Null),out]);
    let result=read_rows(r,&rows).unwrap(); assert!(result.terminal.is_none()); assert_eq!(result.yielded_cell.as_deref(),Some("18"));
    let mut out=output(EXEC,"Script completed",TURN,true);
    out["output"].as_array_mut().unwrap().push(json!({"type":"input_text","text":"Warning: truncated output"}));
    let (r,rows)=fixture(vec![exec(EXEC,Value::Null),out]);
    assert!(read_rows(r,&rows).unwrap().terminal.is_some());
}
#[test]
fn plain_text_or_malformed_header_is_not_native_terminal_evidence() {
    for value in [json!("Script completed\nWall time 1.2 seconds\nOutput:\n"),json!([]),json!([{"type":"input_text","text":"Script completed"}])] {
        let mut out=output(EXEC,"Script completed",TURN,true); out["output"]=value;
        let (r,rows)=fixture(vec![exec(EXEC,Value::Null),out]); assert!(read_rows(r,&rows).is_err());
    }
}
#[test]
fn wrong_turn_and_terminal_id_fail_closed() {
    let (r,rows)=fixture(vec![exec(EXEC,Value::Null),output(EXEC,"Script completed",LATER_TURN,true)]);
    assert_eq!(read_rows(r,&rows).err(),Some("original_output_identity_conflict"));
    let (mut r,rows)=fixture(vec![exec(EXEC,Value::Null),output(EXEC,"Script completed",TURN,true)]);
    r.expected_terminal_item_id=Some("another_item".into());
    assert_eq!(read_rows(r,&rows).err(),Some("terminal_item_identity_mismatch"));
}
#[test]
fn direct_result_does_not_fill_runtime_identity_from_request() {
    let (mut r,rows)=fixture(vec![exec(EXEC,Value::Null),output(EXEC,"Script failed",TURN,true)]);
    r.cell_id="99".to_owned();
    let terminal=read_rows(r,&rows).unwrap().terminal.unwrap();
    assert_eq!(terminal.identity_basis,"original_execute_call");
    assert_eq!(terminal.runtime_cell_id,None);
    assert_eq!(terminal.prompt_originating_call_id,None);
    // The recovery consumer must supply its independently retained call->cell
    // custody join. This canonical direct result cannot validate selector99.
}
#[test]
fn optional_prompt_cell_metadata_is_originating_call_not_runtime_cell() {
    let mut direct=output(EXEC,"Script completed",TURN,true);
    direct["internal_chat_message_metadata_passthrough"]["cell_id"]=json!(EXEC);
    let (r,rows)=fixture(vec![exec(EXEC,Value::Null),direct]);
    let terminal=read_rows(r,&rows).unwrap().terminal.unwrap();
    assert_eq!(terminal.prompt_originating_call_id.as_deref(),Some(EXEC));
    assert_eq!(terminal.runtime_cell_id,None);
    let mut initial=output(EXEC,"Script running with cell ID 18",TURN,true);
    initial["internal_chat_message_metadata_passthrough"]["cell_id"]=json!(EXEC);
    let mut waited=output(WAIT,"Script completed",TURN,false);
    waited["internal_chat_message_metadata_passthrough"]["cell_id"]=json!(EXEC);
    let (r,rows)=fixture(vec![exec(EXEC,Value::Null),initial,wait(WAIT,"18",TURN),waited]);
    let terminal=read_rows(r,&rows).unwrap().terminal.unwrap();
    assert_eq!(terminal.prompt_originating_call_id.as_deref(),Some(EXEC));
    assert_eq!(terminal.runtime_cell_id.as_deref(),Some("18"));
}
#[test]
fn numeric_or_conflicting_prompt_stamp_is_not_runtime_identity() {
    for stamp in [json!("18"),json!("different_originating_call"),json!(18)] {
        let mut out=output(EXEC,"Script completed",TURN,true);
        out["internal_chat_message_metadata_passthrough"]["cell_id"]=stamp;
        let (r,rows)=fixture(vec![exec(EXEC,Value::Null),out]);
        assert!(matches!(read_rows(r,&rows).err(),Some("native_prompt_originating_call_conflict"|"native_prompt_originating_call_invalid")));
    }
}
#[test]
fn waited_runtime_identity_requires_the_actual_original_yield() {
    let (r,rows)=fixture(vec![exec(EXEC,Value::Null),wait(WAIT,"18",TURN),output(WAIT,"Script completed",TURN,false)]);
    assert!(read_rows(r,&rows).unwrap().terminal.is_none());
    let (r,rows)=fixture(vec![exec(EXEC,Value::Null),output(EXEC,"Script running with cell ID 19",TURN,true),
        wait(WAIT,"18",TURN),output(WAIT,"Script completed",TURN,false)]);
    assert_eq!(read_rows(r,&rows).err(),Some("yielded_cell_identity_conflict"));
}
#[test]
fn unrelated_wait_and_private_reasoning_are_not_retained() {
    let mut items=yielded();
    items.extend([wait("other_wait","99",TURN),output("other_wait","Script completed",TURN,false),
        json!({"type":"reasoning","summary":[],"encrypted_content":"PRIVATE_FIXTURE_SENTINEL"})]);
    let (r,rows)=fixture(items); let result=read_rows(r,&rows).unwrap();
    assert!(result.terminal.is_none()); assert_eq!(result.records.len(),2);
    assert!(!serde_json::to_string(&result.records).unwrap().contains("PRIVATE_FIXTURE_SENTINEL"));
}
#[test]
fn duplicate_original_and_wait_outputs_are_rejected() {
    let out=output(EXEC,"Script completed",TURN,true);
    let (r,rows)=fixture(vec![exec(EXEC,Value::Null),out.clone(),out]);
    assert!(read_rows(r,&rows).is_err());
    let mut items=yielded(); let out=output(WAIT,"Script completed",TURN,false);
    items.extend([wait(WAIT,"18",TURN),out.clone(),out]);
    let (r,rows)=fixture(items);
    assert_eq!(read_rows(r,&rows).err(),Some("duplicate_selected_wait_output"));
}
#[test]
fn reused_cell_cannot_join_another_execution() {
    let mut items=yielded();
    items.extend([exec("other_exec",Value::Null),output("other_exec","Script running with cell ID 18",TURN,true),
        wait(WAIT,"18",TURN),output(WAIT,"Script completed",TURN,false)]);
    let (r,rows)=fixture(items);
    assert_eq!(read_rows(r,&rows).err(),Some("native_cell_reused_by_other_execute"));
}
#[test]
fn later_cell_reuse_does_not_invalidate_prior_terminal() {
    let (r,rows)=fixture(vec![exec(EXEC,Value::Null),output(EXEC,"Script completed",TURN,true),
        exec("later_exec",Value::Null),output("later_exec","Script completed",LATER_TURN,true)]);
    assert_eq!(read_rows(r,&rows).unwrap().records.len(),2);
}
#[test]
fn multiple_yields_retain_all_selected_fragments() {
    let mut items=yielded();
    items.extend([wait("wait1","18",TURN),output("wait1","Script running with cell ID 18",TURN,false),
        wait(WAIT,"18",TURN),output(WAIT,"Script completed",TURN,false)]);
    let (r,rows)=fixture(items); let result=read_rows(r,&rows).unwrap();
    assert_eq!(result.records.len(),6); assert_eq!(result.terminal.unwrap().record_index,5);
}
#[test]
fn session_header_and_ordinals_must_match_the_native_source() {
    let (r,rows)=fixture(vec![exec(EXEC,Value::Null)]);
    let mut changed=rows.clone(); changed[0]["payload"]["id"]=json!(LATER_TURN);
    assert_eq!(read_rows(r.clone(),&changed).err(),Some("canonical_session_identity_mismatch"));
    let mut changed=rows.clone(); changed[1]["ordinal"]=json!(5);
    assert_eq!(read_rows(r.clone(),&changed).err(),Some("canonical_ordinal_gap_or_reorder"));
    let mut changed=rows.clone(); changed[1].as_object_mut().unwrap().remove("ordinal");
    assert_eq!(read_rows(r.clone(),&changed).err(),Some("canonical_ordinal_missing"));
    assert_eq!(read_rows(r,&rows[1..]).err(),Some("canonical_session_header_missing"));
}
#[test]
fn exact_canonical_byte_ranges_and_hashes_are_preserved() {
    let (r,rows)=fixture(vec![exec(EXEC,Value::Null),output(EXEC,"Script completed",TURN,true)]);
    let raw=bytes(&rows); let result=read_rows(r,&rows).unwrap();
    assert_eq!(result.source_sha256,hash(&raw));
    for record in result.records {
        let selected=&raw[record.byte_offset as usize..record.end_byte_offset as usize];
        assert_eq!(selected,record.raw_line.as_bytes()); assert_eq!(hash(selected),record.sha256);
    }
}
#[test]
fn incomplete_or_wrong_extent_and_oversized_line_are_rejected() {
    let (mut r,rows)=fixture(vec![]); let mut raw=bytes(&rows); raw.pop(); r.extent_bytes=raw.len() as u64;
    assert_eq!(scan(Cursor::new(raw),&r).err(),Some("canonical_record_incomplete_or_oversized"));
    let raw=bytes(&rows); r.extent_bytes=raw.len() as u64-1;
    assert_eq!(scan(Cursor::new(raw),&r).err(),Some("canonical_extent_not_record_boundary"));
    let raw=vec![b' ';MAX_LINE+1]; r.extent_bytes=raw.len() as u64;
    assert_eq!(scan(Cursor::new(raw),&r).err(),Some("canonical_record_incomplete_or_oversized"));
}

static FIXTURE_SEQUENCE: AtomicU64=AtomicU64::new(0);
struct Files { root: PathBuf, request: Request }
impl Files {
    fn create() -> Self {
        let (mut r,rows)=fixture(vec![exec(EXEC,Value::Null),output(EXEC,"Script completed",TURN,true)]);
        let root=std::env::temp_dir().join(format!("rh-terminal-fixture-{}-{}",std::process::id(),FIXTURE_SEQUENCE.fetch_add(1,Ordering::Relaxed)));
        fs::create_dir(&root).unwrap(); fs::set_permissions(&root,fs::Permissions::from_mode(0o700)).unwrap();
        r.canonical_path=root.join(r.canonical_path.file_name().unwrap());
        r.evidence_path=root.join("evidence.json"); let raw=bytes(&rows);
        fs::write(&r.canonical_path,&raw).unwrap();
        let meta=fs::metadata(&r.canonical_path).unwrap(); r.expected_device=meta.dev(); r.expected_inode=meta.ino();
        r.expected_uid=meta.uid();r.expected_mtime_ns=nanos(&meta).unwrap();r.extent_bytes=meta.len();
        Self {root,request:r}
    }
}
impl Drop for Files { fn drop(&mut self) { fs::remove_dir_all(&self.root).unwrap(); } }
#[test]
fn actual_file_read_preserves_evidence_without_source_mutation_or_overwrite() {
    let fixture=Files::create(); let original=fs::read(&fixture.request.canonical_path).unwrap();
    let summary=run(fixture.request.clone()).unwrap();
    assert_eq!(summary["status"],"terminal_preserved");
    assert_eq!(fs::read(&fixture.request.canonical_path).unwrap(),original);
    let evidence=fs::read(&fixture.request.evidence_path).unwrap();
    assert_eq!(hash(&evidence),summary["evidence"]["sha256"].as_str().unwrap());
    assert_eq!(fs::metadata(&fixture.request.evidence_path).unwrap().permissions().mode()&0o777,0o600);
    assert_eq!(run(fixture.request.clone()).err(),Some("evidence_already_exists"));
}
#[test]
fn filesystem_identity_mismatch_or_redirect_is_rejected() {
    let fixture=Files::create(); let mut bad=fixture.request.clone(); bad.expected_inode+=1;
    assert_eq!(run(bad).err(),Some("canonical_source_identity_changed"));
    let alias=fixture.root.join("alias.jsonl");std::os::unix::fs::symlink(&fixture.request.canonical_path,&alias).unwrap();
    let mut bad=fixture.request.clone();bad.canonical_path=alias;
    assert_eq!(run(bad).err(),Some("path_redirected"));
    let mut bad=fixture.request.clone();bad.expected_rollout_id=LATER_TURN.to_owned();
    assert_eq!(run(bad).err(),Some("rollout_identity_mismatch"));
    assert!(!fixture.request.evidence_path.exists());
}
