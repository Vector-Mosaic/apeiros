//! Optional early vectors for newer completed Mission feeds. The fixed
//! population is the only coverage ledger. Losing this lookahead can cost
//! another index seek, never a source, vector, or coverage obligation.
use super::{MISSION_SCOPE, MissionCut};
use crate::{Engine, Error, Result, STOP_REQUESTED, sqlite::Cell, text};
use serde_json::{Value, json};
use std::collections::{HashSet, VecDeque};
use std::sync::atomic::Ordering;
use std::time::Instant;

// A scheduling page, not a resident allocation or an inference rate.
// Each indexed seek visits at most one passage in any one source. Even
// a new capture with millions of chunks cannot consume a page itself.
const PAGE: usize = 32;

pub struct MissionRefresh {
    file: (u64, u64),
    anchor: String,
    base: i64,
    cut: MissionCut,
    recipe: String,
    dims: i64,
    through: i64,
    ranges: Vec<(i64, i64)>,
    more: VecDeque<(String, i64)>,
    ids: Vec<i64>,
    counts: Vec<u64>,
    next: usize,
    pub examined: usize,
}

fn mismatch() -> Error {
    Error::new(
        "population_binding_mismatch",
        "Recent work requires the original active Mission population",
    )
}

impl Engine {
    /// Constructed only by the finite driver under its existing index lock.
    /// No wire request can ask the daemon to embed an arbitrary passage.
    pub fn mission_refresh(&self, request: &Value) -> Result<MissionRefresh> {
        self.mutation()?;
        let id = text(request, "population_id")?;
        let row = self.population_row(id)?;
        let cut = self.check_mission_request(request, id, &row)?;
        if row[3].text()? != MISSION_SCOPE || row[6].text()? != "embedding" {
            return Err(mismatch());
        }
        let base = row[2].integer()?;
        Ok(MissionRefresh {
            file: self.index_file_identity,
            anchor: id.into(),
            base,
            cut,
            recipe: row[0].text()?.into(),
            dims: row[1].integer()?,
            through: base,
            ranges: Vec::new(),
            more: VecDeque::new(),
            ids: Vec::new(),
            counts: Vec::new(),
            next: 0,
            examined: 0,
        })
    }
}

impl MissionRefresh {
    pub fn counts(&self) -> &[u64] {
        &self.counts[self.next..]
    }

    fn verify(&self, engine: &Engine) -> Result<()> {
        engine.mutation()?;
        if engine.index_file_identity != self.file {
            return Err(mismatch());
        }
        if STOP_REQUESTED.load(Ordering::Relaxed) {
            return Err(Error::new(
                "interrupted",
                "Stopped during recent Mission lookahead",
            ));
        }
        Ok(())
    }

    /// New feeds can join ahead of a large earlier feed. Within a feed,
    /// step backwards using the generation index. Ingestion assigns one
    /// new generation per source. Revisit longer sources in round-robin order.
    fn heads(&mut self, engine: &Engine) -> Result<Vec<i64>> {
        let mut sources = self
            .more
            .drain(..PAGE.min(self.more.len()))
            .collect::<Vec<_>>();
        if let Some(&(lo, hi)) = self.ranges.last() {
            let rows = engine.db.rows(
                "SELECT generation,record_id FROM sources INDEXED BY internal_source_generation
                 WHERE corpus='internal' AND mission_id=? AND generation>? AND generation<=?
                 ORDER BY generation DESC LIMIT ?",
                &[
                    self.cut.root.mission_id.as_str().into(),
                    lo.into(),
                    hi.into(),
                    (PAGE as i64).into(),
                ],
            )?;
            self.ranges.pop();
            if rows.len() == PAGE {
                self.ranges.push((lo, rows[PAGE - 1][0].integer()? - 1));
            }
            for r in rows {
                sources.push((r[1].text()?.to_owned(), -1));
            }
        }
        self.examined = sources.len();
        if sources.is_empty() {
            return Ok(Vec::new());
        }
        // Both the first lookup and the existence probe use the unique
        // (record_id, ordinal) index. Ordinals need not be contiguous.
        let rows = engine.db.rows(
            "SELECT p.id,p.record_id,p.ordinal, EXISTS(SELECT 1 FROM passages q
                 WHERE q.record_id=p.record_id AND q.ordinal>p.ordinal)
             FROM json_each(?) h CROSS JOIN passages p ON p.id=(
                SELECT id FROM passages WHERE record_id=json_extract(h.value,'$[0]')
                AND ordinal>json_extract(h.value,'$[1]') ORDER BY ordinal LIMIT 1)",
            &[serde_json::to_string(&sources)?.into()],
        )?;
        let mut ids = Vec::with_capacity(rows.len());
        for r in rows {
            ids.push(r[0].integer()?);
            if r[3].integer()? != 0 {
                self.more
                    .push_back((r[1].text()?.to_owned(), r[2].integer()?));
            }
        }
        Ok(ids)
    }

    /// Always resolve by occurrence, never by a digest-only pending queue
    /// (which spans unrelated roots). Membership, passage notices and live
    /// custody are checked before tokenization, before inference and inside
    /// the commit. After inference an existing vector must still compare
    /// byte-for-byte with the new result in put_embeddings_transaction.
    fn rows(&self, engine: &Engine, ids: &[i64], committing: bool) -> Result<Vec<Vec<Cell>>> {
        let mut selected = json!({"corpora":["internal"],"revision_scope":"retained",
            "snapshot":self.through,"index_id":engine.index_id});
        self.cut.fields(&mut selected);
        let (predicate, bindings) = crate::search::retained_passage_predicate(engine, &selected)?;
        let mut args = vec![
            serde_json::to_string(ids)?.into(),
            self.base.into(),
            self.anchor.as_str().into(),
            i64::from(committing).into(),
            self.recipe.as_str().into(),
        ];
        args.extend(bindings);
        args.push(self.through.into());
        let sql = format!(
            "SELECT p.text_sha256,p.text,length(CAST(p.text AS BLOB)),s.source_id,p.id
             FROM json_each(?) j CROSS JOIN passages p ON p.id=j.value
                CROSS JOIN sources s ON s.record_id=p.record_id
             WHERE s.generation>? AND NOT EXISTS(SELECT 1 FROM embedding_population_items i
                 WHERE i.population_id=? AND i.text_sha256=p.text_sha256)
               AND (? OR NOT EXISTS(SELECT 1 FROM vectors v
                 WHERE v.recipe_id=? AND v.text_sha256=p.text_sha256))
               AND {predicate} AND {} ORDER BY j.key",
            crate::transport::VECTOR_INPUT
        );
        let mut seen = HashSet::new();
        let mut eligible = Vec::new();
        for row in engine.db.rows(&sql, &args)? {
            if seen.insert(row[0].text()?.to_owned()) {
                eligible.push(row);
            }
        }
        Ok(eligible)
    }

    /// Do at most one bounded page of preparation, including when every
    /// candidate is already represented. An empty result is never evidence
    /// of full coverage. Reopening starts at the newest declaration.
    pub fn plan(&mut self, engine: &Engine) -> Result<()> {
        self.verify(engine)?;
        self.examined = 0;
        if !self.counts().is_empty() {
            return Ok(());
        }
        let (through, cut) = engine
            .mission_declaration(&self.cut.root, engine.generation()?)?
            .ok_or_else(mismatch)?;
        if through < self.through || cut < self.cut.project_commit_cut {
            return Err(mismatch());
        }
        if through > self.through {
            self.ranges.push((self.through, through));
            self.through = through;
            self.cut.project_commit_cut = cut;
        }
        let ids = self.heads(engine)?;
        if ids.is_empty() {
            return Ok(());
        }
        let rows = self.rows(engine, &ids, false)?;
        if rows.is_empty() {
            return Ok(());
        }
        self.verify(engine)?;
        (self.counts, self.ids) = engine.order_rows(&rows, &self.recipe, self.dims)?;
        self.next = 0;
        Ok(())
    }

    pub fn embed(&mut self, engine: &Engine, n: usize) -> Result<Value> {
        self.verify(engine)?;
        if n == 0 || n > self.counts().len() {
            return Err(Error::new(
                "invalid_request",
                "Invalid recent Mission batch size",
            ));
        }
        let start = Instant::now();
        let ids = &self.ids[self.next..self.next + n];
        let rows = self.rows(engine, ids, false)?;
        let mut receipt = json!({"snapshot":self.through,"project_commit_cut":self.cut.project_commit_cut,
            "completed":0,"inserted":0,"coverage_advanced":false});
        if rows.len() == n {
            self.verify(engine)?;
            let inference = engine.infer_rows(
                &rows,
                &self.recipe,
                self.dims,
                Some(&self.counts()[..n]),
                start,
            )?;
            let transaction = Instant::now();
            engine.db.exec("BEGIN IMMEDIATE")?;
            let result = (|| -> Result<()> {
                // A correction can land during a model frame. No bytes from
                // the changed selection may enter the vector table.
                let valid = self.rows(engine, ids, true)?;
                let mut unchanged = valid.len() == rows.len();
                for (prior, current) in rows.iter().zip(valid) {
                    unchanged &= prior[4].integer()? == current[4].integer()?
                        && prior[0].text()? == current[0].text()?
                        && prior[3].text()? == current[3].text()?
                        && prior[1].text()? == current[1].text()?;
                }
                if unchanged {
                    let commit = engine.put_embeddings_transaction(&inference.write, false)?;
                    receipt["completed"] = json!(n);
                    receipt["inserted"] = commit["inserted"].clone();
                    receipt["generation"] = commit["generation"].clone();
                }
                engine.db.exec("COMMIT")
            })();
            if let Err(e) = result {
                let _ = engine.db.exec("ROLLBACK");
                return Err(e);
            }
            receipt = inference.report(receipt, transaction.elapsed().as_secs_f64());
        }
        self.next += n;
        Ok(receipt)
    }
}
