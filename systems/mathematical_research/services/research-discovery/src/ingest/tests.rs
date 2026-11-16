use super::*;
fn temp() -> PathBuf {
    let path = std::env::temp_dir().join(format!(
        "rh-literature-test-{}-{}",
        std::process::id(),
        TEMP_ID.fetch_add(1, Ordering::Relaxed)
    ));
    private_dir(&path).unwrap();
    path
}
#[test]
fn chunks_preserve_complete_text_and_lines() {
    let text = format!("{}\n{}\nlast", "a".repeat(11900), "β".repeat(100));
    let chunks = text_units(&text);
    assert_eq!(
        chunks.iter().map(|x| x.2.as_str()).collect::<String>(),
        text
    );
    assert_eq!((chunks[0].0, chunks[0].1), (1, 1));
    assert_eq!((chunks[1].0, chunks[1].1), (2, 3));
}
#[test]
fn archive_paths_never_allow_escape_or_absolute_names() {
    assert!(archive_member_name(Path::new("../outside.tex")).is_err());
    assert!(archive_member_name(Path::new("/root/source.tex")).is_err());
    assert_eq!(
        archive_member_name(Path::new("./paper/main.tex")).unwrap(),
        "./paper/main.tex"
    );
}
#[test]
fn original_path_is_rebound_only_under_selected_library() {
    assert_eq!(
        relative_original(
            Path::new("/srv/qualified-library"),
            "/example/research-data/literature/papers/a.pdf"
        )
        .unwrap(),
        "papers/a.pdf"
    );
    assert!(relative_original(Path::new("/srv/qualified-library"), "/etc/passwd").is_err());
}
#[test]
fn dataset_descriptions_do_not_gain_original_publication_status() {
    let input = Input {
        source_id: "s".into(),
        work_id: "w".into(),
        title: "t".into(),
        version: Value::Null,
        relative_path: "a.pdf".into(),
        sha256: "a".repeat(64),
        media_type: "application/pdf".into(),
        container: None,
        metadata: json!({}),
        qualifications: vec!["original scope".into()],
        relations: vec![],
    };
    let source = source_record(&input, vec![], vec!["page has no extractable text".into()]);
    assert_eq!(source["availability"], "partial");
    assert_eq!(
        source["qualifications"][0],
        "Acquisition record (before this extraction): original scope"
    );
    assert_eq!(source["qualifications"][1], "page has no extractable text");
}

#[test]
fn source_reads_reject_changed_bytes_symlinks_and_parent_paths() {
    use std::os::unix::fs::symlink;
    let root = temp();
    fs::write(root.join("paper.pdf"), b"exact original").unwrap();
    let sha = digest(b"exact original");
    assert_eq!(
        bound_original(&root, "paper.pdf", &sha).unwrap(),
        root.join("paper.pdf")
    );
    symlink(root.join("paper.pdf"), root.join("alias.pdf")).unwrap();
    assert!(bound_original(&root, "alias.pdf", &sha).is_err());
    assert!(bound_original(&root, "../paper.pdf", &sha).is_err());
    fs::write(root.join("paper.pdf"), b"changed original").unwrap();
    assert!(bound_original(&root, "paper.pdf", &sha).is_err());
    fs::remove_dir_all(root).unwrap();
}

#[test]
fn dataset_without_statement_rows_remains_discoverable_as_metadata() {
    let paper = json!({"paper_id":"0707.2312v3","title":"Integer partitions and exclusion statistics","authors":"Original authors","summary":"Original abstract with $n \\to \\infty$.","journal_ref":null,"link":"https://arxiv.org/abs/0707.2312v3"});
    let location = json!({"table":"paper","paper_id":"0707.2312v3","row_group":0,"row_in_group":7,"input_sha256":"a".repeat(64)});
    let passage = dataset_metadata_passage(
        &paper,
        location.clone(),
        json!({"dataset_revision":"exact-revision"}),
    );
    assert_eq!(passage["representation"], "bibliographic_metadata");
    assert_eq!(passage["location"], location);
    let text = passage["text"].as_str().unwrap();
    assert!(text.contains(paper["title"].as_str().unwrap()));
    assert!(text.contains(paper["summary"].as_str().unwrap()));
    assert!(
        passage["qualifications"][0]
            .as_str()
            .unwrap()
            .contains("no extracted theorem")
    );
    assert!(!text.contains("journal_ref: null"));
}

#[test]
fn long_dataset_records_reconstruct_exact_utf8_with_original_locations() {
    for representation in [
        "theorem_statement",
        "generated_description",
        "bibliographic_metadata",
    ] {
        // Both ordinary line boundaries and a line exceeding the fragment target
        // occur here; UTF8 characters must never be cut or silently replaced.
        let body = format!(
            "{}\n{}\n",
            "ζ(s) = ∑ n⁻ˢ\n".repeat(900),
            "αβγ🙂".repeat(2100)
        );
        let passage = json!({"passage_id":"statement-15968","ordinal":0,"text":body,"representation":representation,"location":{"table":"theorem","theorem_id":"15968","name":"Original theorem name","label":"original-label","row_group":0,"row_in_group":15968,"input_sha256":"a".repeat(64)},"extraction_recipe":{"id":"recipe"},"qualifications":["Dataset record; original publication not supplied."]});
        let parts = fragment_dataset_passages(vec![passage.clone()]).unwrap();
        assert!(parts.len() > 2);
        let mut reconstructed = String::new();
        for (i, part) in parts.iter().enumerate() {
            let text = part["text"].as_str().unwrap();
            assert!(text.len() <= DATASET_FRAGMENT_BYTES);
            assert_eq!(part["ordinal"], i);
            assert_eq!(part["representation"], representation);
            assert_eq!(part["location"]["utf8_byte_start"], reconstructed.len());
            reconstructed.push_str(text);
            assert_eq!(part["location"]["utf8_byte_end"], reconstructed.len());
            assert_eq!(
                part["location"]["record_text_sha256"],
                digest(body.as_bytes())
            );
            assert_eq!(part["location"]["record_text_utf8_bytes"], body.len());
            assert_eq!(part["location"]["fragment_count"], parts.len());
            assert_eq!(part["location"]["is_complete_record_text"], false);
            for key in [
                "table",
                "theorem_id",
                "name",
                "label",
                "row_group",
                "row_in_group",
                "input_sha256",
            ] {
                assert_eq!(part["location"][key], passage["location"][key]);
            }
            assert!(
                part["qualifications"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .any(|q| q.as_str().unwrap().contains("not a complete statement"))
            );
        }
        assert_eq!(reconstructed, body);
        assert_eq!(fragment_dataset_passages(vec![passage]).unwrap(), parts);
    }
}

#[test]
fn short_dataset_statement_keeps_whole_text_and_identity() {
    let passage = json!({"passage_id":"statement-7","ordinal":0,"text":"Exact whole statement: α ≤ β.","representation":"theorem_statement","location":{"theorem_id":"7"},"extraction_recipe":{},"qualifications":[]});
    assert_eq!(
        fragment_dataset_passages(vec![passage.clone()]).unwrap(),
        vec![passage]
    );
}

#[test]
fn tex_source_is_retained_without_execution_or_replacement_characters() {
    use flate2::{Compression, write::GzEncoder};
    let root = temp();
    let original = root.join("source.gz");
    let text =
        "\\documentclass{article}\n\\immediate\\write18{touch should-not-exist}\n$\\alpha > 0$\n";
    let mut gzip = GzEncoder::new(File::create(&original).unwrap(), Compression::default());
    gzip.write_all(text.as_bytes()).unwrap();
    gzip.finish().unwrap();
    let input = Input {
        source_id: "tex-source".into(),
        work_id: "work".into(),
        title: "Source".into(),
        version: json!("v1"),
        relative_path: "source.gz".into(),
        sha256: file_digest(&original).unwrap(),
        media_type: "application/gzip".into(),
        container: Some("single_tex".into()),
        metadata: json!({}),
        qualifications: vec![],
        relations: vec![],
    };
    let (passages, gaps) = extract_tex(&input, &original, &json!({"id":RECIPE})).unwrap();
    assert!(gaps.is_empty());
    assert_eq!(
        passages
            .iter()
            .map(|v| v["text"].as_str().unwrap())
            .collect::<String>(),
        text
    );
    assert_eq!(passages[0]["location"]["line_start"], 1);
    assert!(!root.join("should-not-exist").exists());
    let mut collected = Vec::new();
    let mut unavailable = Vec::new();
    tex_passages(
        &input,
        "legacy.tex",
        vec![0xff, 0xfe],
        &json!({}),
        &mut collected,
        &mut unavailable,
    )
    .unwrap();
    assert!(collected.is_empty());
    assert_eq!(unavailable.len(), 1);
    fs::remove_dir_all(root).unwrap();
}

fn parquet_fixture(path: &Path) {
    use parquet::data_type::{ByteArray, ByteArrayType};
    use parquet::file::writer::SerializedFileWriter;
    use parquet::schema::parser::parse_message_type;
    let schema = Arc::new(
        parse_message_type(
            "message schema { REQUIRED BINARY paper_id (UTF8); REQUIRED BINARY title (UTF8); }",
        )
        .unwrap(),
    );
    let mut writer =
        SerializedFileWriter::new(File::create(path).unwrap(), schema, Default::default()).unwrap();
    for group in [
        [("a", "First"), ("b", "Second")],
        [("c", "Third"), ("d", "Fourth")],
    ] {
        let mut row_group = writer.next_row_group().unwrap();
        for column_index in 0..2 {
            let values: Vec<ByteArray> = group
                .iter()
                .map(|row| ByteArray::from(if column_index == 0 { row.0 } else { row.1 }))
                .collect();
            let mut column = row_group.next_column().unwrap().unwrap();
            column
                .typed::<ByteArrayType>()
                .write_batch(&values, None, None)
                .unwrap();
            column.close().unwrap();
        }
        row_group.close().unwrap();
    }
    writer.close().unwrap();
}

#[test]
fn parquet_resume_uses_exact_row_group_offset_and_no_duplicate_join_rows() {
    let root = temp();
    let parquet = root.join("paper.parquet");
    parquet_fixture(&parquet);
    let state = initialize_state(&root.join("state.sqlite")).unwrap();
    let progress = Progress::open(&root).unwrap();
    import_table(&state, &parquet, "exact-dataset", "paper", &progress).unwrap();
    assert_eq!(
        state
            .scalar("SELECT count(*) FROM dataset_rows", &[])
            .unwrap(),
        4
    );
    state
        .run("DELETE FROM dataset_rows WHERE row_id='d'", &[])
        .unwrap();
    state
        .run(
            "UPDATE dataset_progress SET row_group=1,row_offset=1,completed=3,finished=0",
            &[],
        )
        .unwrap();
    import_table(&state, &parquet, "exact-dataset", "paper", &progress).unwrap();
    assert_eq!(
        state
            .scalar("SELECT count(*) FROM dataset_rows", &[])
            .unwrap(),
        4
    );
    let rows = state
        .rows(
            "SELECT payload,row_group,row_in_group FROM dataset_rows WHERE row_id='d'",
            &[],
        )
        .unwrap();
    let row: Value = serde_json::from_str(rows[0][0].text().unwrap()).unwrap();
    assert_eq!(row["title"], "Fourth");
    assert_eq!(rows[0][1].integer().unwrap(), 1);
    assert_eq!(rows[0][2].integer().unwrap(), 1);
    drop(state);
    fs::remove_dir_all(root).unwrap();
}

fn transcription_fixture() -> (Input, Value) {
    let input = Input {
        source_id: "exact-book".into(),
        work_id: "book".into(),
        title: "Book".into(),
        version: json!("second edition"),
        relative_path: "book.pdf".into(),
        sha256: "a".repeat(64),
        media_type: "application/pdf".into(),
        container: None,
        metadata: json!({}),
        qualifications: vec![],
        relations: vec![],
    };
    let review = json!({
        "source_id":"exact-book", "original_sha256":"a".repeat(64),
        "checked_by":"named source reviewer", "checked_at":"2026-11-15",
        "review_method":"original_page_comparison",
        "passages":[{"pdf_page":2,"scope":"complete theorem statement, not proof",
            "text":"For every x > 0, f(x) = integral exp(-x t) mu(dt).",
            "reviewed_page_image_sha256":"b".repeat(64)}]
    });
    (input, review)
}

#[test]
fn source_checked_transcription_supplements_raw_text_and_preserves_exact_navigation() {
    let (input, review) = transcription_fixture();
    let source: transcriptions::SourceTranscriptions =
        serde_json::from_value(review.clone()).unwrap();
    let raw = json!({"passage_id":"original-raw","ordinal":0,"text":"damaged original extraction",
        "representation":"pdf_text","location":{"pdf_page":2,"page_count":3,"original_sha256":input.sha256}});
    let next_page = json!({"passage_id":"next-raw","ordinal":1,"text":"original next-page proof context",
        "representation":"pdf_text","location":{"pdf_page":3,"page_count":3,"original_sha256":input.sha256}});
    let mut passages = vec![raw.clone(), next_page.clone()];
    transcriptions::append(&input, &source, 3, &mut passages).unwrap();
    assert_eq!(passages[0], raw);
    assert_eq!(passages[2]["passage_id"], next_page["passage_id"]);
    assert_eq!(passages[2]["text"], next_page["text"]);
    assert_eq!(passages[2]["ordinal"], 2);
    let added = &passages[1];
    assert_eq!(added["representation"], "source_checked_transcription");
    assert_eq!(added["text"], review["passages"][0]["text"]);
    assert_eq!(added["location"]["pdf_page"], 2);
    assert_eq!(added["location"]["transcription_kind"], "scope");
    assert_eq!(
        added["location"]["reviewed_pages"],
        json!([{"pdf_page":2,"reviewed_page_image_sha256":"b".repeat(64)}])
    );
    assert_eq!(added["location"]["original_sha256"], input.sha256);
    assert_eq!(
        added["location"]["transcribed_scope"],
        review["passages"][0]["scope"]
    );
    assert_eq!(
        added["extraction_recipe"]["checked_by"],
        review["checked_by"]
    );
    assert!(
        added["qualifications"][0]
            .as_str()
            .unwrap()
            .contains("not the complete page or proof")
    );
    let mut changed = review;
    changed["passages"][0]["text"] = "A deliberately corrected transcription.".into();
    let mut newer = vec![raw];
    transcriptions::append(
        &input,
        &serde_json::from_value(changed).unwrap(),
        3,
        &mut newer,
    )
    .unwrap();
    assert_ne!(added["passage_id"], newer[1]["passage_id"]);
}

#[test]
fn transcription_rejects_wrong_original_source_page_or_undeclared_review() {
    let (input, original) = transcription_fixture();
    for (pointer, value) in [
        ("/source_id", json!("other-book")),
        ("/original_sha256", json!("c".repeat(64))),
        ("/review_method", json!("not compared")),
        ("/passages/0/pdf_page", json!(0)),
        ("/passages/0/pdf_page", json!(4)),
        ("/passages/0/text", json!("")),
        ("/passages/0/reviewed_page_image_sha256", json!("missing")),
    ] {
        let mut changed = original.clone();
        *changed.pointer_mut(pointer).unwrap() = value;
        let source: transcriptions::SourceTranscriptions = serde_json::from_value(changed).unwrap();
        let mut passages = vec![];
        assert!(
            transcriptions::append(&input, &source, 3, &mut passages).is_err(),
            "{pointer}"
        );
        assert!(passages.is_empty());
    }
}

#[test]
fn transcription_manifest_is_closed_and_rejects_duplicate_sources() {
    let root = temp();
    let path = root.join("transcriptions.json");
    let (_, source) = transcription_fixture();
    let mut manifest =
        json!({"schema":"rh.source_checked_transcriptions.v1","sources":[source.clone()]});
    fs::write(&path, serde_json::to_vec(&manifest).unwrap()).unwrap();
    assert_eq!(transcriptions::load(Some(&path)).unwrap().len(), 1);
    manifest["sources"].as_array_mut().unwrap().push(source);
    fs::write(&path, serde_json::to_vec(&manifest).unwrap()).unwrap();
    assert!(transcriptions::load(Some(&path)).is_err());
    manifest["sources"].as_array_mut().unwrap().pop();
    manifest["sources"][0]["unrecognized"] = true.into();
    fs::write(&path, serde_json::to_vec(&manifest).unwrap()).unwrap();
    assert!(transcriptions::load(Some(&path)).is_err());
    fs::remove_dir_all(root).unwrap();
}

#[test]
fn clean_page_and_mathematical_unit_preserve_kind_and_complete_page_provenance() {
    let (input, mut review) = transcription_fixture();
    review["passages"][0]["kind"] = "clean_page".into();
    review["passages"][0]["scope"] = "all mathematics on the page, including on-page proof".into();
    review["passages"].as_array_mut().unwrap().push(json!({
        "pdf_page":3,"kind":"mathematical_unit",
        "scope":"complete theorem with definitions from pages 1 and 2; proof excluded",
        "text":"Definitions and hypotheses. Complete theorem statement.",
        "reviewed_page_image_sha256":"c".repeat(64),
        "supporting_pages":[
            {"pdf_page":2,"reviewed_page_image_sha256":"b".repeat(64)},
            {"pdf_page":1,"reviewed_page_image_sha256":"d".repeat(64)}
        ]
    }));
    let source: transcriptions::SourceTranscriptions = serde_json::from_value(review).unwrap();
    let raw = json!({"passage_id":"raw-proof","ordinal":0,"text":"unchanged original proof context",
        "representation":"pdf_text","location":{"pdf_page":2,"original_sha256":input.sha256}});
    let mut passages = vec![raw.clone()];
    transcriptions::append(&input, &source, 3, &mut passages).unwrap();
    assert_eq!(passages[0], raw);
    assert_eq!(passages[1]["location"]["transcription_kind"], "clean_page");
    assert!(
        passages[1]["qualifications"][0]
            .as_str()
            .unwrap()
            .contains("on-page proof text")
    );
    let unit = &passages[2];
    assert_eq!(unit["representation"], "source_checked_transcription");
    assert_eq!(unit["location"]["pdf_page"], 3);
    assert_eq!(unit["location"]["original_sha256"], input.sha256);
    assert_eq!(unit["location"]["transcription_kind"], "mathematical_unit");
    assert_eq!(
        unit["location"]["reviewed_pages"],
        json!([
            {"pdf_page":1,"reviewed_page_image_sha256":"d".repeat(64)},
            {"pdf_page":2,"reviewed_page_image_sha256":"b".repeat(64)},
            {"pdf_page":3,"reviewed_page_image_sha256":"c".repeat(64)}
        ])
    );
    assert!(
        unit["qualifications"][0]
            .as_str()
            .unwrap()
            .contains("does not claim to transcribe all those pages or a complete proof")
    );
}

#[test]
fn mathematical_unit_rejects_incomplete_or_ambiguous_supporting_page_bindings() {
    let (input, mut review) = transcription_fixture();
    review["passages"][0]["kind"] = "mathematical_unit".into();
    for supporting in [
        json!([{"pdf_page":0,"reviewed_page_image_sha256":"c".repeat(64)}]),
        json!([{"pdf_page":4,"reviewed_page_image_sha256":"c".repeat(64)}]),
        json!([{"pdf_page":2,"reviewed_page_image_sha256":"b".repeat(64)}]),
        json!([{"pdf_page":1,"reviewed_page_image_sha256":"not-a-digest"}]),
        json!([
            {"pdf_page":1,"reviewed_page_image_sha256":"c".repeat(64)},
            {"pdf_page":1,"reviewed_page_image_sha256":"d".repeat(64)}
        ]),
    ] {
        review["passages"][0]["supporting_pages"] = supporting;
        let source: transcriptions::SourceTranscriptions =
            serde_json::from_value(review.clone()).unwrap();
        let mut passages = vec![];
        assert!(transcriptions::append(&input, &source, 3, &mut passages).is_err());
        assert!(passages.is_empty());
    }
    review["passages"][0]["supporting_pages"] = json!([
        {"pdf_page":1,"reviewed_page_image_sha256":"c".repeat(64)}
    ]);
    for kind in ["scope", "clean_page"] {
        review["passages"][0]["kind"] = kind.into();
        let source: transcriptions::SourceTranscriptions =
            serde_json::from_value(review.clone()).unwrap();
        let mut passages = vec![];
        assert!(transcriptions::append(&input, &source, 3, &mut passages).is_err());
        assert!(passages.is_empty());
    }
    review["passages"][0]["kind"] = "generated_summary".into();
    assert!(serde_json::from_value::<transcriptions::SourceTranscriptions>(review).is_err());
}
