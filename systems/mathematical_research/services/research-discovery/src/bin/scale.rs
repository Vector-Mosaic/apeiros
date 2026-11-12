//! Reproducible storage/query-cost fixture, never a mathematical embedding model.
//! Writes only an empty or explicitly marked synthetic index. Every committed
//! batch advances its durable cursor atomically; SIGTERM rolls back that batch.
use rh_research_discovery::embeddings::{encode, signature};
use rh_research_discovery::sqlite::{Cell, Db};
use rh_research_discovery::{Engine, Error, Result, STOP_REQUESTED, fold, sha256};
use serde_json::{Value, json};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::Ordering;
use std::time::{Instant, SystemTime, UNIX_EPOCH};

const KIND: &str = "synthetic-signature-scale-v1";
const RECIPE: &str = "synthetic-rademacher4096-cost-only-v1";
const DIMENSIONS: usize = 4096;
const PER_SOURCE: u64 = 12;

extern "C" fn stop(_: i32) {
    STOP_REQUESTED.store(true, Ordering::Relaxed);
}
fn emit(value: Value) -> Result<()> {
    let mut out = io::stdout().lock();
    writeln!(out, "{value}")?;
    out.flush()?;
    Ok(())
}
fn timestamp() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs()
}
fn vector(index: u64) -> Vec<f32> {
    // Signs are deterministic and normalized, with no semantic interpretation.
    let mut state = index.wrapping_add(0x9e3779b97f4a7c15);
    (0..DIMENSIONS)
        .map(|_| {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            if state & 1 == 0 { -0.015625 } else { 0.015625 }
        })
        .collect()
}
fn initialize(path: &Path) -> Result<Db> {
    drop(Engine::open(path, true)?);
    let db = Db::open(path, true)?;
    db.exec("PRAGMA foreign_keys=ON; PRAGMA synchronous=FULL;")?;
    let marker = db.rows("SELECT value FROM meta WHERE key='benchmark_kind'", &[])?;
    if marker.is_empty() {
        if db.scalar("SELECT COUNT(*) FROM sources", &[])? != 0 {
            return Err(Error::new(
                "benchmark_target",
                "Refusing a nonempty unmarked index",
            ));
        }
        db.exec("BEGIN IMMEDIATE")?;
        db.run(
            "INSERT INTO meta VALUES('benchmark_kind',?)",
            &[KIND.into()],
        )?;
        db.exec("INSERT INTO meta VALUES('benchmark_completed','0'); UPDATE meta SET value='1' WHERE key='generation';")?;
        db.run(
            "INSERT INTO embedding_recipes VALUES(?,?,1)",
            &[RECIPE.into(), (DIMENSIONS as i64).into()],
        )?;
        db.exec("COMMIT")?;
    } else if marker[0][0].text()? != KIND {
        return Err(Error::new(
            "benchmark_target",
            "Synthetic fixture identity differs",
        ));
    }
    Ok(db)
}
fn completed(db: &Db) -> Result<u64> {
    Ok(db.scalar(
        "SELECT CAST(value AS INTEGER) FROM meta WHERE key='benchmark_completed'",
        &[],
    )? as u64)
}
fn insert(db: &Db, index: u64, generation_batch: u64) -> Result<()> {
    let source_number = index / PER_SOURCE;
    let source_id = format!("synthetic-cost-source-{source_number}");
    let record = sha256(source_id.as_bytes());
    if index % PER_SOURCE == 0 {
        let source = json!({"source_id":source_id,"work_id":source_id,"version":"synthetic-v1","corpus":"external","title":"Synthetic scale fixture; not mathematics","original":{"sha256":record,"media_type":"application/x-synthetic-fixture","locator":"synthetic-only"},"metadata":{"benchmark_kind":KIND},"qualifications":["No original publication; synthetic cost measurement only"],"relations":[],"availability":"available"});
        db.run(
            "INSERT INTO sources VALUES(?,?,'external',NULL,NULL,1,?)",
            &[
                record.clone().into(),
                source_id.clone().into(),
                source.to_string().into(),
            ],
        )?;
        db.run(
            "INSERT INTO source_state VALUES(?,1,'available','[]')",
            &[source_id.clone().into()],
        )?;
        db.run(
            "INSERT INTO source_current VALUES(?,0,1,1)",
            &[source_id.into()],
        )?;
    }
    // Moderate source text creates realistic FTS and source joins. Text is
    // intentionally synthetic rather than copied from research records.
    let body = format!(
        "Synthetic passage number {index:012}. Unique marker benchmark{index:012}. Consider a sequence with explicitly stated hypotheses and a comparison family. The generating function has a formal expansion; this fixture asserts no theorem, no equivalence and no result about the Riemann Hypothesis. Exact source conditions and qualifications belong to the original mathematical argument. This repeated explanatory text models searchable storage only. Its random vector has no relationship to mathematical meaning."
    );
    let digest = sha256(body.as_bytes());
    let ordinal = index % PER_SOURCE;
    let id = format!("p{ordinal}");
    let descriptor = json!({"passage_id":id,"ordinal":ordinal,"text":body,"representation":if index%2==0{"theorem_statement"}else{"generated_description"},"location":{"synthetic_row":index},"extraction_recipe":KIND,"qualifications":["Synthetic cost fixture"]});
    db.run("INSERT INTO passages(record_id,passage_id,ordinal,text,folded,text_sha256,representation,descriptor) VALUES(?,?,?,?,?,?,?,?)", &[record.into(),id.into(),(ordinal as i64).into(),body.clone().into(),fold(&body).into(),digest.clone().into(),descriptor["representation"].as_str().unwrap().into(),descriptor.to_string().into()])?;
    let values = vector(index);
    let generation = if generation_batch == 0 {
        1
    } else {
        1 + index / generation_batch
    };
    db.run(
        "INSERT INTO vectors VALUES(?,?,?,?,?,?)",
        &[
            RECIPE.into(),
            digest.into(),
            (DIMENSIONS as i64).into(),
            (generation as i64).into(),
            Cell::Blob(signature(&values)),
            Cell::Blob(encode(&values)),
        ],
    )?;
    Ok(())
}
fn storage_bytes(path: &Path) -> u64 {
    [
        path.to_path_buf(),
        PathBuf::from(format!("{}-wal", path.display())),
        PathBuf::from(format!("{}-shm", path.display())),
    ]
    .iter()
    .filter_map(|p| p.metadata().ok())
    .map(|m| m.len())
    .sum()
}
fn populate(path: &Path, target: u64, batch: u64) -> Result<bool> {
    let db = initialize(path)?;
    let generation_batch = db
        .rows(
            "SELECT value FROM meta WHERE key='benchmark_generation_batch'",
            &[],
        )?
        .first()
        .map(|r| {
            r[0].text()?
                .parse::<u64>()
                .map_err(|_| Error::new("benchmark_metadata", "Invalid stored generation batch"))
        })
        .transpose()?
        .unwrap_or(0);
    let initial = completed(&db)?;
    let mut cursor = initial;
    let start = Instant::now();
    emit(
        json!({"event":"population_started","unix_seconds":timestamp(),"completed":cursor,"target":target,"batch":batch,"vector_generation_batch":generation_batch,"dimensions":DIMENSIONS,"recipe_id":RECIPE,"meaning":"Synthetic storage/query cost only; no embedding or mathematical relevance claim"}),
    )?;
    while cursor < target {
        if STOP_REQUESTED.load(Ordering::Relaxed) {
            break;
        }
        let end = target.min(cursor + batch);
        let batch_start = Instant::now();
        db.exec("BEGIN IMMEDIATE")?;
        let result = (|| {
            for index in cursor..end {
                if STOP_REQUESTED.load(Ordering::Relaxed) {
                    return Err(Error::new(
                        "interrupted",
                        "Uncommitted synthetic batch rolled back",
                    ));
                }
                insert(&db, index, generation_batch)?;
            }
            db.run(
                "UPDATE meta SET value=? WHERE key='benchmark_completed'",
                &[end.to_string().into()],
            )?;
            let generation = if generation_batch == 0 {
                1
            } else {
                1 + (end - 1) / generation_batch
            };
            db.run(
                "UPDATE meta SET value=? WHERE key='generation'",
                &[generation.to_string().into()],
            )?;
            db.exec("COMMIT")
        })();
        if let Err(error) = result {
            db.exec("ROLLBACK")?;
            if error.code == "interrupted" {
                break;
            }
            return Err(error);
        }
        cursor = end;
        let elapsed = start.elapsed().as_secs_f64();
        let rate = (cursor - initial) as f64 / elapsed;
        emit(
            json!({"event":"batch_committed","unix_seconds":timestamp(),"completed":cursor,"target":target,"batch_seconds":batch_start.elapsed().as_secs_f64(),"elapsed_seconds":elapsed,"passages_per_second":rate,"estimated_remaining_seconds":(target-cursor) as f64/rate,"storage_bytes":storage_bytes(path)}),
        )?;
    }
    db.exec("PRAGMA wal_checkpoint(PASSIVE)")?;
    emit(
        json!({"event":if cursor==target{"population_complete"}else{"population_stopped"},"unix_seconds":timestamp(),"completed":completed(&db)?,"target":target,"storage_bytes":storage_bytes(path),"elapsed_seconds":start.elapsed().as_secs_f64(),"maximum_repeated_passages":batch}),
    )?;
    Ok(cursor >= target)
}
fn queries(path: &Path, repeats: u64) -> Result<()> {
    let db = initialize(path)?;
    let count = completed(&db)?;
    drop(db);
    if count == 0 {
        return Err(Error::new(
            "benchmark_empty",
            "Populate synthetic passages before querying",
        ));
    }
    let mut engine = Engine::open(path, false)?;
    let vector = vector(count / 2);
    for (matching, scope) in [
        ("literal", "retained"),
        ("description", "retained"),
        ("description", "current"),
    ] {
        for repeat in 0..repeats {
            if STOP_REQUESTED.load(Ordering::Relaxed) {
                return Ok(());
            }
            let mut request = json!({"operation":"search","matching":matching,"corpora":["external"],"revision_scope":scope,"query":format!("benchmark{:012}",count/2),"limit":25,"candidate_limit":4096});
            if matching == "description" {
                request["recipe_id"] = json!(RECIPE);
                request["query_vector"] = json!(vector);
            }
            let start = Instant::now();
            let result = engine.execute(request)?;
            emit(
                json!({"event":"query_complete","unix_seconds":timestamp(),"matching":matching,"revision_scope":scope,"repeat":repeat,"passages":count,"seconds":start.elapsed().as_secs_f64(),"returned":result["items"].as_array().map(Vec::len),"coverage":result["coverage"],"candidate_scope":result["candidate_scope"],"storage_bytes":storage_bytes(path),"includes_selected_scope_count":true,"includes_query_embedding":false}),
            )?;
        }
    }
    Ok(())
}
fn run() -> Result<()> {
    unsafe {
        libc::signal(libc::SIGINT, stop as *const () as libc::sighandler_t);
        libc::signal(libc::SIGTERM, stop as *const () as libc::sighandler_t);
    }
    let args: Vec<String> = std::env::args().skip(1).collect();
    if !(5..=6).contains(&args.len()) || !matches!(args[0].as_str(), "populate" | "query" | "both")
    {
        return Err(Error::new(
            "usage",
            "rh-discovery-scale populate|query|both ABSOLUTE_DATABASE TARGET_PASSAGES BATCH_PASSAGES QUERY_REPEATS [VECTOR_GENERATION_BATCH]; optional generation layout can only be selected before population; fixture is synthetic, resumable and SIGTERM-stoppable",
        ));
    }
    let path = PathBuf::from(&args[1]);
    let number = |at: usize| {
        args[at]
            .parse::<u64>()
            .ok()
            .filter(|n| *n > 0 && *n < i64::MAX as u64)
            .ok_or_else(|| Error::new("usage", "Counts must be positive integers"))
    };
    let target = number(2)?;
    let batch = number(3)?;
    let repeats = number(4)?;
    if args.len() == 6 {
        let generations = number(5)?.to_string();
        let db = initialize(&path)?;
        let prior = db.rows(
            "SELECT value FROM meta WHERE key='benchmark_generation_batch'",
            &[],
        )?;
        let unchanged = prior
            .first()
            .is_some_and(|r| r[0].text().ok() == Some(generations.as_str()));
        if completed(&db)? > 0 && !unchanged {
            return Err(Error::new(
                "benchmark_metadata",
                "Existing fixture generations cannot be rewritten",
            ));
        }
        db.run(
            "INSERT OR REPLACE INTO meta(key,value) VALUES('benchmark_generation_batch',?)",
            &[generations.into()],
        )?;
    }
    let finished = if args[0] != "query" {
        populate(&path, target, batch)?
    } else {
        true
    };
    if finished && args[0] != "populate" {
        queries(&path, repeats)?;
    }
    Ok(())
}
fn main() {
    if let Err(error) = run() {
        let _ = emit(json!({"event":"failed","code":error.code,"message":error.message}));
        std::process::exit(1);
    }
}
