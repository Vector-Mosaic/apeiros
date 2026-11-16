//! Source-checked clean pages and mathematical scopes, never replacing originals.
use super::*;
use std::collections::BTreeSet;

const SCHEMA: &str = "rh.source_checked_transcriptions.v1";

pub(super) fn implementation_digest() -> String {
    digest(include_bytes!("transcriptions.rs"))
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct SourceTranscriptions {
    source_id: String,
    original_sha256: String,
    checked_by: String,
    checked_at: String,
    review_method: String,
    passages: Vec<PageTranscription>,
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct PageTranscription {
    pdf_page: usize,
    #[serde(default, skip_serializing_if = "TranscriptionKind::is_scope")]
    kind: TranscriptionKind,
    scope: String,
    text: String,
    reviewed_page_image_sha256: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    supporting_pages: Vec<ReviewedPage>,
}

#[derive(Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
enum TranscriptionKind {
    #[default]
    Scope,
    CleanPage,
    MathematicalUnit,
}

impl TranscriptionKind {
    fn is_scope(&self) -> bool {
        *self == Self::Scope
    }

    fn qualification(self) -> &'static str {
        match self {
            Self::Scope => {
                "Source-checked derived transcription of the named page scope, not the complete page or proof. Raw extraction and original page remain available; no scientific admission follows from transcription review."
            }
            Self::CleanPage => {
                "Source-checked clean transcription of the named page's mathematical content, including on-page proof text where present; layout and headers may be normalized. It does not complete a proof continued on other pages. Raw extraction and original page remain available; no scientific admission follows from transcription review."
            }
            Self::MathematicalUnit => {
                "Source-checked mathematical unit of the named scope, assembling its statement and necessary definitions/hypotheses from the listed reviewed pages. It does not claim to transcribe all those pages or a complete proof. Raw extraction and original pages remain available; no scientific admission follows from transcription review."
            }
        }
    }
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct ReviewedPage {
    pdf_page: usize,
    reviewed_page_image_sha256: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Manifest {
    schema: String,
    sources: Vec<SourceTranscriptions>,
}

fn valid_digest(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|b| b.is_ascii_hexdigit())
}

fn validate(source: &SourceTranscriptions) -> Result<()> {
    if source.source_id.trim().is_empty()
        || !valid_digest(&source.original_sha256)
        || source.checked_by.trim().is_empty()
        || source.checked_at.trim().is_empty()
        || source.review_method != "original_page_comparison"
        || source.passages.is_empty()
    {
        return Err(error(
            "transcription requires exact source/digest, original-page review provenance and passages",
        ));
    }
    let mut locations = BTreeSet::new();
    for page in &source.passages {
        if page.pdf_page == 0
            || page.scope.trim().is_empty()
            || page.text.trim().is_empty()
            || !valid_digest(&page.reviewed_page_image_sha256)
            || !locations.insert((page.pdf_page, &page.scope))
        {
            return Err(error(
                "invalid or duplicate source-checked transcription scope/page",
            ));
        }
        // A clean page has one source page. Cross-page assembly must be
        // explicitly identified as a mathematical unit, never a page extract.
        if !page.supporting_pages.is_empty() && page.kind != TranscriptionKind::MathematicalUnit {
            return Err(error(
                "supporting pages require an explicit mathematical_unit kind",
            ));
        }
        let mut reviewed_pages = BTreeSet::from([page.pdf_page]);
        for supporting in &page.supporting_pages {
            if supporting.pdf_page == 0
                || !valid_digest(&supporting.reviewed_page_image_sha256)
                || !reviewed_pages.insert(supporting.pdf_page)
            {
                return Err(error("invalid or duplicate reviewed supporting page"));
            }
        }
    }
    Ok(())
}

pub(super) fn load(path: Option<&Path>) -> Result<BTreeMap<String, SourceTranscriptions>> {
    let Some(path) = path else {
        return Ok(BTreeMap::new());
    };
    if !path.is_absolute() || path.canonicalize()? != path {
        return Err(error(
            "transcription_manifest requires an exact absolute path",
        ));
    }
    let manifest: Manifest = serde_json::from_reader(BufReader::new(File::open(path)?))?;
    if manifest.schema != SCHEMA || manifest.sources.is_empty() {
        return Err(error(
            "unsupported or empty source-checked transcription manifest",
        ));
    }
    let mut result = BTreeMap::new();
    for source in manifest.sources {
        validate(&source)?;
        let id = source.source_id.clone();
        if result.insert(id, source).is_some() {
            return Err(error("duplicate transcription source identity"));
        }
    }
    Ok(result)
}

pub(super) fn append(
    input: &Input,
    source: &SourceTranscriptions,
    page_count: usize,
    passages: &mut Vec<Value>,
) -> Result<()> {
    validate(source)?;
    if source.source_id != input.source_id
        || source.original_sha256 != input.sha256
        || input.media_type != "application/pdf"
    {
        return Err(error(
            "transcription does not bind the selected exact PDF original",
        ));
    }
    // The caller obtains this count from the digest-checked original, even if
    // no page has usable raw text. Transcription cannot assert its own extent.
    if page_count == 0
        || source.passages.iter().any(|p| {
            p.pdf_page > page_count || p.supporting_pages.iter().any(|s| s.pdf_page > page_count)
        })
    {
        return Err(error(
            "transcription page is outside the exact original PDF",
        ));
    }
    let recipe = json!({
        "id": SCHEMA,
        "implementation_sha256": implementation_digest(),
        "source_record_sha256": digest(&serde_json::to_vec(source)?),
        "review_method": source.review_method,
        "checked_by": source.checked_by,
        "checked_at": source.checked_at,
        "review_meaning": "Declared comparison with original page images; not machine-verified mathematical correctness or proof validation."
    });
    for page in &source.passages {
        let mut reviewed_pages = page.supporting_pages.clone();
        reviewed_pages.push(ReviewedPage {
            pdf_page: page.pdf_page,
            reviewed_page_image_sha256: page.reviewed_page_image_sha256.clone(),
        });
        reviewed_pages.sort_by_key(|p| p.pdf_page);
        passages.push(passage(
            input,
            page.text.clone(),
            "source_checked_transcription",
            json!({"pdf_page":page.pdf_page,"page_count":page_count,"original_sha256":input.sha256,
                "transcription_kind":page.kind,"transcribed_scope":page.scope,
                "reviewed_page_image_sha256":page.reviewed_page_image_sha256,
                "reviewed_pages":reviewed_pages}),
            passages.len(),
            &recipe,
            vec![page.kind.qualification().into()],
        ));
    }
    order_by_original_page(passages);
    Ok(())
}

pub(super) fn order_by_original_page(passages: &mut [Value]) {
    // Stable order retains raw extraction chunks within their original page.
    // A supplement's neighboring context must not be the end of an entire book.
    passages.sort_by_key(|p| {
        (
            p["location"]["pdf_page"].as_u64().unwrap_or(u64::MAX),
            p["representation"] == "source_checked_transcription",
        )
    });
    for (ordinal, passage) in passages.iter_mut().enumerate() {
        passage["ordinal"] = ordinal.into();
    }
}
