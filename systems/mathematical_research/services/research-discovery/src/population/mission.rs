//! Frozen vector work for one completed Core feed declaration.
use super::MISSION_SCOPE;
use crate::sqlite::Cell;
use crate::{Engine, Error, Result, sha256, text};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct MissionRoot {
    pub project_id: String,
    pub mission_id: String,
    pub root_identity: String,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct MissionCut {
    #[serde(flatten)]
    pub root: MissionRoot,
    pub project_commit_cut: i64,
}

impl MissionRoot {
    fn coverage_scope(&self) -> String {
        // Core keys internal declarations by the compact, sorted JSON identity.
        let bytes = serde_json::to_vec(&std::collections::BTreeMap::from([
            ("project_id", &self.project_id),
            ("mission_id", &self.mission_id),
            ("root_identity", &self.root_identity),
        ]))
        .expect("string-valued root identity");
        format!("internal:{}", sha256(&bytes))
    }
    fn bindings(&self) -> Vec<Cell> {
        vec![
            self.project_id.as_str().into(),
            self.mission_id.as_str().into(),
            self.root_identity.as_str().into(),
        ]
    }
}

impl MissionCut {
    pub(super) fn from_request(request: &Value) -> Result<Self> {
        Ok(Self {
            root: MissionRoot {
                project_id: text(request, "project_id")?.to_owned(),
                mission_id: text(request, "mission_id")?.to_owned(),
                root_identity: text(request, "root_identity")?.to_owned(),
            },
            project_commit_cut: request["project_commit_cut"]
                .as_i64()
                .filter(|cut| *cut >= 0)
                .ok_or_else(|| {
                    Error::new(
                        "invalid_request",
                        "A nonnegative project_commit_cut is required",
                    )
                })?,
        })
    }

    pub fn fields(&self, request: &mut Value) {
        let fields = json!(self);
        request
            .as_object_mut()
            .expect("object request")
            .extend(fields.as_object().unwrap().clone());
    }
}

impl Engine {
    pub(super) fn mission_declaration(
        &self,
        root: &MissionRoot,
        snapshot: i64,
    ) -> Result<Option<(i64, i64)>> {
        let rows=self.db.rows("SELECT generation,document FROM coverage WHERE scope=? AND generation<=? ORDER BY generation DESC LIMIT 1",
            &[root.coverage_scope().into(),snapshot.into()])?;
        let Some(row) = rows.first() else {
            return Ok(None);
        };
        let declaration: Value = serde_json::from_str(row[1].text()?)?;
        if declaration["corpus"] != "internal"
            || declaration["mission_id"] != root.mission_id
            || declaration["project_id"] != root.project_id
            || declaration["root_identity"] != root.root_identity
        {
            return Err(Error::new(
                "population_binding_mismatch",
                "Internal feed declaration disagrees with its root",
            ));
        }
        let cut = declaration["indexed_project_commit"]
            .as_i64()
            .filter(|n| *n >= 0)
            .ok_or_else(|| {
                Error::new("invalid_coverage", "Internal feed lacks its completed cut")
            })?;
        Ok(Some((row[0].integer()?, cut)))
    }

    /// Passive admission discovery for the finite CLI. This does not allocate a model or create a population.
    pub fn mission_vector_selection(
        &self,
        index: &str,
        root: &MissionRoot,
        recipe: &str,
        dimensions: usize,
    ) -> Result<Value> {
        self.snapshot(&json!({"index_id":index}))?;
        let mut answer = json!({"index_id":index,"scope":MISSION_SCOPE,"recipe_id":recipe,"dimensions":dimensions,
            "project_id":root.project_id,"mission_id":root.mission_id,"root_identity":root.root_identity,"resume":false,
            "supports_refresh_on_upkeep":true});
        // On an existing pre-upgrade index the first selection is deliberately read-only.
        let has_populations=self.db.scalar("SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='embedding_mission_populations')",&[])?!=0;
        if has_populations {
            let mut args = vec![index.into()];
            args.extend(root.bindings());
            args.extend([recipe.into(), (dimensions as i64).into()]);
            let rows = self.db.rows(
                "SELECT p.population_id,p.snapshot,m.project_commit_cut
                FROM embedding_populations p
                CROSS JOIN embedding_mission_populations m ON m.population_id=p.population_id
                WHERE m.index_id=? AND m.project_id=? AND m.mission_id=? AND m.root_identity=?
                  AND p.recipe_id=? AND p.dimensions=? AND p.scope='internal_mission_retained'
                  AND p.phase!='complete' ORDER BY p.snapshot,p.population_id LIMIT 1",
                &args,
            )?;
            if let Some(row) = rows.first() {
                answer["population_id"] = json!(row[0].text()?);
                answer["snapshot_generation"] = json!(row[1].integer()?);
                answer["project_commit_cut"] = json!(row[2].integer()?);
                answer["state"] = json!("ready");
                answer["resume"] = json!(true);
                return Ok(answer);
            }
        }
        let Some((snapshot, cut)) = self.mission_declaration(root, self.generation()?)? else {
            answer["state"] = json!("unavailable");
            answer["reason"] = json!("no_completed_internal_feed");
            return Ok(answer);
        };
        let id = format!(
            "mission-retained-{}",
            sha256(&serde_json::to_vec(&json!([
                index, root, recipe, dimensions, snapshot, cut
            ]))?)
        );
        let complete = if has_populations {
            let mut args = vec![
                id.as_str().into(),
                index.into(),
                recipe.into(),
                (dimensions as i64).into(),
                snapshot.into(),
                cut.into(),
            ];
            args.extend(root.bindings());
            self.db.scalar("SELECT EXISTS(
                SELECT 1 FROM embedding_mission_populations m JOIN embedding_populations p USING(population_id)
                WHERE population_id=? AND m.index_id=? AND p.recipe_id=? AND p.dimensions=?
                  AND p.snapshot=? AND m.project_commit_cut=? AND m.project_id=? AND m.mission_id=? AND m.root_identity=?
                  AND p.phase='complete')",&args)?!=0
        } else {
            false
        };
        answer["population_id"] = json!(id);
        answer["snapshot_generation"] = json!(snapshot);
        answer["project_commit_cut"] = json!(cut);
        answer["state"] = json!(if complete { "up_to_date" } else { "ready" });
        Ok(answer)
    }

    pub(super) fn mission_population(&self, id: &str) -> Result<MissionCut> {
        let rows = self.db.rows(
            "SELECT project_id,mission_id,root_identity,project_commit_cut
             FROM embedding_mission_populations WHERE population_id=? AND index_id=?",
            &[id.into(), self.index_id.as_str().into()],
        )?;
        let row = rows.first().ok_or_else(|| {
            Error::new(
                "population_binding_mismatch",
                "Missing persisted Mission population binding",
            )
        })?;
        Ok(MissionCut {
            root: MissionRoot {
                project_id: row[0].text()?.into(),
                mission_id: row[1].text()?.into(),
                root_identity: row[2].text()?.into(),
            },
            project_commit_cut: row[3].integer()?,
        })
    }

    pub(super) fn bind_mission_population(
        &self,
        id: &str,
        cut: &MissionCut,
        snapshot: i64,
    ) -> Result<()> {
        if self.mission_declaration(&cut.root, snapshot)?
            != Some((snapshot, cut.project_commit_cut))
        {
            return Err(Error::new(
                "population_binding_mismatch",
                "Snapshot must identify the completed internal feed declaration for this root and scientific cut",
            ));
        }
        if self.db.scalar(
            "SELECT EXISTS(SELECT 1 FROM embedding_mission_populations WHERE population_id=?)",
            &[id.into()],
        )? != 0
        {
            // The caller rechecks the persisted index, root, cut and recipe.
            return Ok(());
        }
        let mut args = vec![id.into(), self.index_id.as_str().into()];
        args.extend(cut.root.bindings());
        args.push(cut.project_commit_cut.into());
        // A completed population of the same recipe, index and root proves
        // previous coverage. Freeze that predecessor once for every resumed page.
        let mut previous = vec![self.index_id.as_str().into()];
        previous.extend(cut.root.bindings());
        previous.extend([id.into(), snapshot.into(), cut.project_commit_cut.into()]);
        let prior = self.db.rows(
            "SELECT p.snapshot,m.project_commit_cut
             FROM embedding_mission_populations m JOIN embedding_populations p USING(population_id)
             JOIN embedding_populations new ON new.population_id=?5
                  AND new.recipe_id=p.recipe_id AND new.dimensions=p.dimensions
             WHERE m.index_id=?1 AND m.project_id=?2 AND m.mission_id=?3 AND m.root_identity=?4
               AND p.phase='complete' AND p.snapshot<?6 AND m.project_commit_cut<=?7
             ORDER BY m.project_commit_cut DESC,p.snapshot DESC LIMIT 1",
            &previous,
        )?;
        let (base_generation, base_commit) = match prior.first() {
            Some(row) => (row[0].integer()?, row[1].integer()?),
            None => (-1, -1),
        };
        args.extend([base_generation.into(), base_commit.into()]);
        self.db.run("INSERT OR IGNORE INTO embedding_mission_populations
              (population_id,index_id,project_id,mission_id,root_identity,project_commit_cut,base_generation,base_commit)
              VALUES(?,?,?,?,?,?,?,?)",&args)?;
        if self.mission_population(id)? != *cut {
            return Err(Error::new(
                "population_binding_mismatch",
                "Population already belongs to a different Mission, root or cut",
            ));
        }
        Ok(())
    }

    pub(super) fn prepare_mission_rows(
        &self,
        request: &Value,
        cursor: i64,
        upper: i64,
        batch: i64,
        recipe: &str,
    ) -> Result<Vec<Vec<Cell>>> {
        let mut selected = json!({"corpora":["internal"],"revision_scope":"retained","snapshot":request["snapshot"],"index_id":request["index_id"]});
        MissionCut::from_request(request)?.fields(&mut selected);
        let (predicate, mut args) = crate::search::retained_passage_predicate(self, &selected)?;
        // Enumerate only the declared Mission's source range. A global passage-ID
        // scan or recipe-wide pending queue would touch other roots and corpora.
        // Already embedded digests require neither text I/O nor per-cut work rows.
        let id = text(request, "population_id")?;
        let base=self.db.rows("SELECT base_generation,base_commit FROM embedding_mission_populations WHERE population_id=?",&[id.into()])?;
        let (base_generation, base_commit) = (base[0][0].integer()?, base[0][1].integer()?);
        let mut bound = Vec::<Cell>::new();
        let from = if base_generation < 0 {
            "FROM sources s INDEXED BY source_cut CROSS JOIN passages p ON p.record_id=s.record_id"
        } else {
            let mission = text(request, "mission_id")?;
            let snapshot = request["snapshot"].as_i64().unwrap();
            let cut = request["project_commit_cut"].as_i64().unwrap();
            bound.extend([
                mission.into(),
                base_generation.into(),
                snapshot.into(),
                mission.into(),
                base_commit.into(),
                cut.into(),
                base_generation.into(),
                mission.into(),
            ]);
            // New scientific cuts can admit an already indexed source. A state
            // change can also make an old retained occurrence eligible again.
            "FROM (
                SELECT record_id FROM sources INDEXED BY internal_source_generation
                    WHERE corpus='internal' AND mission_id=? AND generation>? AND generation<=?
                UNION SELECT record_id FROM sources INDEXED BY source_cut
                    WHERE corpus='internal' AND mission_id=? AND source_commit>? AND source_commit<=?
                UNION SELECT s.record_id FROM source_state st INDEXED BY source_state_changes
                    CROSS JOIN sources s INDEXED BY source_identity ON s.source_id=st.source_id
                    WHERE st.generation>? AND s.corpus='internal' AND s.mission_id=?
             ) changed CROSS JOIN sources s ON s.record_id=changed.record_id
               CROSS JOIN passages p ON p.record_id=s.record_id"
        };
        let sql = format!(
            "SELECT p.id,p.text_sha256,length(CAST(p.text AS BLOB)) {from}
             WHERE p.id>? AND p.id<=?
               AND NOT EXISTS(SELECT 1 FROM vectors v WHERE v.recipe_id=? AND v.text_sha256=p.text_sha256)
               AND {predicate} AND {} ORDER BY p.id LIMIT ?", crate::transport::VECTOR_INPUT
        );
        bound.extend([cursor.into(), upper.into(), recipe.into()]);
        bound.append(&mut args);
        bound.push(request["snapshot"].as_i64().unwrap().into());
        bound.push(batch.into());
        self.db.rows(&sql, &bound)
    }

    pub(super) fn check_mission_request(
        &self,
        request: &Value,
        id: &str,
        row: &[Cell],
    ) -> Result<MissionCut> {
        let cut = MissionCut::from_request(request)?;
        if request["index_id"].as_str() != Some(self.index_id.as_str())
            || request["snapshot"].as_i64() != Some(row[2].integer()?)
            || request["scope"] != MISSION_SCOPE
            || self.mission_population(id)? != cut
            || request
                .get("recipe_id")
                .is_some_and(|v| v.as_str() != row[0].text().ok())
            || request
                .get("dimensions")
                .is_some_and(|v| v.as_i64() != row[1].integer().ok())
        {
            return Err(Error::new(
                "population_binding_mismatch",
                "Operation differs from its frozen index, recipe, generation, Mission or scientific cut",
            ));
        }
        Ok(cut)
    }

    /// Reuse a vector completed by a concurrent producer and rebind or retire
    /// an occurrence whose custody changed. Recheck inside the commit if
    /// inference was in flight; no denied text is persisted or sent again.
    pub(super) fn reconcile_mission_batch(
        &self,
        request: &Value,
        rows: &[Vec<Cell>],
        recipe: &str,
        in_transaction: bool,
    ) -> Result<Option<Value>> {
        let sql = format!(
            "SELECT i.text_sha256,i.text_bytes,
                    (? AND EXISTS(SELECT 1 FROM vectors v WHERE v.recipe_id=? AND v.text_sha256=i.text_sha256)) AS represented
             FROM json_each(?) selected CROSS JOIN passages p ON p.id=selected.value
                  CROSS JOIN sources s ON s.record_id=p.record_id
                  CROSS JOIN embedding_population_items i ON i.population_id=? AND i.text_sha256=p.text_sha256
             WHERE i.done=0 AND i.passage_id=p.id
               AND (represented OR (SELECT availability FROM source_state WHERE source_id=s.source_id
                                    ORDER BY generation DESC LIMIT 1) NOT IN ('available','partial')
                    OR NOT ({}))",crate::source_fidelity::ELIGIBLE_AT_SNAPSHOT);
        let id = text(request, "population_id")?;
        let ids: Vec<_> = rows.iter().map(|r| r[4].integer()).collect::<Result<_>>()?;
        // A concurrent producer may finish before our inference, allowing reuse.
        // After inference, retain the normal exact-vector conflict check at commit.
        let args = [
            i64::from(!in_transaction).into(),
            recipe.into(),
            serde_json::to_string(&ids)?.into(),
            id.into(),
            i64::MAX.into(),
        ];
        let mut changed = self.db.rows(&sql, &args)?;
        if changed.is_empty() {
            return Ok(None);
        }
        if !in_transaction {
            self.db.exec("BEGIN IMMEDIATE")?;
        }
        let result = (|| {
            if !in_transaction {
                changed = self.db.rows(&sql, &args)?;
            }
            let mut selected = json!({"corpora":["internal"],"revision_scope":"retained","snapshot":request["snapshot"],"index_id":request["index_id"]});
            MissionCut::from_request(request)?.fields(&mut selected);
            let (predicate, mut bindings) =
                crate::search::retained_passage_predicate(self, &selected)?;
            bindings.push(request["snapshot"].as_i64().unwrap().into());
            let alternate = format!(
                "SELECT p.id FROM passages p INDEXED BY passage_vector_lookup JOIN sources s ON s.record_id=p.record_id WHERE p.text_sha256=? AND {predicate} AND {} LIMIT 1",
                crate::transport::VECTOR_INPUT
            );
            let mut reused = 0i64;
            let mut reused_bytes = 0i64;
            let mut withdrawn = 0i64;
            let mut withdrawn_bytes = 0i64;
            let mut replaced = 0i64;
            for row in &changed {
                let digest = row[0].text()?;
                if row[2].integer()? == 1 {
                    self.db.run("UPDATE embedding_population_items SET done=1 WHERE population_id=? AND text_sha256=?",&[id.into(),digest.into()])?;
                    reused += 1;
                    reused_bytes += row[1].integer()?;
                } else {
                    let mut args = vec![digest.into()];
                    args.extend_from_slice(&bindings);
                    if let Some(new) = self.db.rows(&alternate, &args)?.first() {
                        self.db.run("UPDATE embedding_population_items SET passage_id=? WHERE population_id=? AND text_sha256=?",&[new[0].clone(),id.into(),digest.into()])?;
                        replaced += 1;
                    } else {
                        self.db.run("DELETE FROM embedding_population_items WHERE population_id=? AND text_sha256=?",&[id.into(),digest.into()])?;
                        withdrawn += 1;
                        withdrawn_bytes += row[1].integer()?;
                    }
                }
            }
            self.db.run("UPDATE embedding_mission_populations SET withdrawn_texts=withdrawn_texts+? WHERE population_id=?",&[withdrawn.into(),id.into()])?;
            self.db.run("UPDATE embedding_populations
                  SET target_texts=target_texts-?,target_bytes=target_bytes-?,
                      completed_texts=completed_texts+?,completed_bytes=completed_bytes+?,
                      phase=CASE WHEN target_texts-?=completed_texts+? THEN 'complete' ELSE phase END
                  WHERE population_id=?",&[withdrawn.into(),withdrawn_bytes.into(),reused.into(),reused_bytes.into(),withdrawn.into(),reused.into(),id.into()])?;
            if !in_transaction {
                self.db.exec("COMMIT")?;
            }
            let mut status = self.population_status(request)?;
            status["scope_reconciled"] =
                json!({"withdrawn":withdrawn,"reused":reused,"replaced_occurrences":replaced});
            Ok(Some(status))
        })();
        if result.is_err() && !in_transaction {
            let _ = self.db.exec("ROLLBACK");
        }
        result
    }
}
