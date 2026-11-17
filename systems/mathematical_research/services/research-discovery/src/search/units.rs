//! Exact internal unit/context identity. Context is separately discoverable;
//! linking it never changes source authority or invents a standalone theorem.
use crate::{Engine, Error, Result, text};
use serde_json::{Value, json};

pub(super) const V2: &str = "core-authorized-semantic-units-v2";
pub(super) const V3: &str = "core-authorized-linked-semantic-units-v3";

pub(super) fn recognized(recipe: Option<&str>) -> bool {
    matches!(recipe, Some(V2 | V3))
}

impl Engine {
    pub(crate) fn attach_owner_context_navigation(&self, hit: &mut Value) -> Result<()> {
        let passage = &hit["passage"];
        if passage["extraction_recipe"].as_str() != Some(V3) {
            return Ok(());
        }
        let Some(reference) = passage["location"].get("owner_context_ref") else {
            if matches!(
                passage["location"]["unit_role"].as_str(),
                Some("authored_entry" | "navigation")
            ) {
                return Err(Error::new(
                    "index_corrupt",
                    "Authored entry has no enclosing context identity",
                ));
            }
            return Ok(());
        };
        let unit = reference["semantic_unit"]
            .as_i64()
            .filter(|v| *v >= 0)
            .ok_or_else(|| Error::new("index_corrupt", "Invalid enclosing context unit"))?;
        let digest = text(reference, "semantic_unit_sha256")?;
        let record = text(hit, "record_id")?;
        let representation = text(passage, "representation")?;
        let rows = self.db.rows(
            "SELECT descriptor FROM passages WHERE record_id=? AND representation=? AND json_extract(descriptor,'$.extraction_recipe')=? AND json_extract(descriptor,'$.location.unit_role')='owner_context' AND json_extract(descriptor,'$.location.semantic_unit')=? AND json_extract(descriptor,'$.location.semantic_unit_sha256')=? ORDER BY ordinal,id",
            &[record.into(), representation.into(), V3.into(), unit.into(), digest.into()],
        )?;
        if rows.is_empty() {
            return Err(Error::new(
                "index_corrupt",
                "Linked enclosing context is absent",
            ));
        }
        let mut reads = Vec::new();
        for (index, row) in rows.iter().enumerate() {
            let descriptor: Value = serde_json::from_str(row[0].text()?)?;
            if descriptor["location"]["fragment_count"].as_u64() != Some(rows.len() as u64)
                || descriptor["location"]["fragment_index"].as_u64() != Some(index as u64)
            {
                return Err(Error::new(
                    "index_corrupt",
                    "Linked enclosing context has incomplete fragments",
                ));
            }
            let handle = format!("rd1:{record}:{}", text(&descriptor, "passage_id")?);
            reads.push(json!({"handle":handle,"location":descriptor["location"],
                "representation":descriptor["representation"],"qualifications":descriptor["qualifications"],
                "read":{"operation":"read","handle":handle}}));
        }
        hit["owner_context_reads"] = json!(reads);
        Ok(())
    }
}
