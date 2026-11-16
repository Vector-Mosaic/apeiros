use rh_research_discovery::ingest;
use serde_json::{Value, json};
use std::io::Read;
use std::path::PathBuf;

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let result = execute(&args);
    match result {
        Ok(value) => {
            println!("{value}");
            if value["status"] == "partial" {
                std::process::exit(1);
            }
        }
        Err(e) => {
            println!(
                "{}",
                json!({"status":"error","error":{"code":"literature_preparation_failed","message":e.to_string()}})
            );
            std::process::exit(1);
        }
    }
}
fn arg(args: &[String], name: &str) -> Result<String, Box<dyn std::error::Error + Send + Sync>> {
    let i = args
        .iter()
        .position(|s| s == name)
        .ok_or_else(|| format!("missing {name}"))?;
    Ok(args
        .get(i + 1)
        .ok_or_else(|| format!("missing value for {name}"))?
        .clone())
}
fn execute(args: &[String]) -> Result<Value, Box<dyn std::error::Error + Send + Sync>> {
    let operation = args.first().map(String::as_str).unwrap_or("usage");
    let allowed = match operation {
        "prepare" => &["--config"][..],
        "inspect-dataset" => &["--library-root"][..],
        "render-page" => &[
            "--library-root",
            "--output-root",
            "--page",
            "--context-id",
            "--dpi",
        ][..],
        _ => &[][..],
    };
    let mut seen = std::collections::HashSet::new();
    for pair in args.get(1..).unwrap_or(&[]).chunks(2) {
        if pair.len() != 2 || !allowed.contains(&pair[0].as_str()) || !seen.insert(pair[0].as_str())
        {
            return Err("unsupported, duplicate or valueless option; use usage".into());
        }
    }
    match args.first().map(String::as_str).unwrap_or("usage") {
        "usage" | "--help" => Ok(json!({
            "tool":"rh-literature-ingest","commands":[
                {"command":"prepare --config FILE","effects":"Read exact acquired originals; write derived extraction/checkpoints/index only. No scientific Store, provider, embedding, production or schedule effects.","config":{"library_root":"absolute exact collection directory","output_root":"absolute private derived-preparation directory","index_path":"absolute discovery index","source_ids":"optional exact identities; empty includes acquired originals","include_dataset":"boolean, default true","dataset_paper_ids":"optional exact paper-ID cohort; empty includes all dataset papers","ocr":"boolean, default false","transcription_manifest":"optional absolute path to rh.source_checked_transcriptions.v1; adds source-checked page scopes, clean mathematical pages or complete units with reviewed supporting pages; retains raw extraction and original bytes"}},
                {"command":"inspect-dataset --library-root DIR","effects":"Read exact acquired Parquet digests, schemas, row-group sizes and a few paper identities; no preparation/index mutation."},
                {"command":"render-page --library-root DIR --output-root DIR --page N --context-id ID [--dpi N]","input":"Exact trusted engine source record on stdin; caller must select it through authorized read, not supply an arbitrary path.","effects":"Verify selected original digest; render one PDF page; remove successful temporary render; retain failed diagnostic output."}
            ],"recovery":"SIGTERM/SIGINT stops exact active extraction child and retains completed pages/sources/dataset batches; repeat same config to resume. Read output_root/progress.jsonl and result.json.",
            "qualification":"Source support is not qualified execution. Build/test/prepare on staging.example.invalid with admitted source. Corpus-scale duration/recovery qualification required before long operation."
        })),
        "prepare" => {
            let path = PathBuf::from(arg(args, "--config")?);
            let config: ingest::Config = serde_json::from_reader(std::fs::File::open(path)?)?;
            ingest::run(config)
        }
        "inspect-dataset" => ingest::inspect_dataset(&PathBuf::from(arg(args, "--library-root")?)),
        "render-page" => {
            ingest::install_signal_handlers();
            let mut input = String::new();
            std::io::stdin().read_to_string(&mut input)?;
            let source: Value = serde_json::from_str(&input)?;
            let dpi = if args.iter().any(|s| s == "--dpi") {
                arg(args, "--dpi")?.parse()?
            } else {
                150
            };
            ingest::render_page(
                &PathBuf::from(arg(args, "--library-root")?),
                &source,
                arg(args, "--page")?.parse()?,
                &arg(args, "--context-id")?,
                dpi,
                &PathBuf::from(arg(args, "--output-root")?),
            )
        }
        _ => Err("unknown operation; use usage".into()),
    }
}
