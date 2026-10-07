//! Bounded structural guards, invoked by the native content guard route.
//! Tiny records are explicitly flushed to exercise fanout without large text.
use super::*;
use std::collections::BTreeMap;

#[derive(Default)]
struct Memory {
    blocks: BTreeMap<String, Vec<u8>>,
    writes: usize,
}
impl BlockIo for Memory {
    fn read_block(&mut self, digest: &str) -> Result<Vec<u8>> {
        self.blocks
            .get(digest)
            .cloned()
            .ok_or_else(|| fail("guard block is absent"))
    }
    fn write_block(&mut self, body: &[u8]) -> Result<String> {
        let digest = crate::model::digest(body);
        if self.blocks.get(&digest).is_some_and(|prior| prior != body) {
            return Err(fail("guard content digest collision"));
        }
        self.blocks.insert(digest.clone(), body.to_vec());
        self.writes += 1;
        Ok(digest)
    }
}
fn require(ok: bool, message: &str) -> Result<()> {
    if ok { Ok(()) } else { Err(fail(message)) }
}
fn rejected<T>(result: Result<T>, message: &str) -> Result<()> {
    require(result.is_err(), message)
}
fn key(index: u64) -> Vec<u8> {
    // Leave a key between consecutive records for strict/floor boundary guards.
    ((index + 1) * 2).to_be_bytes().to_vec()
}
fn record(index: u64) -> Record {
    Record {
        key: key(index),
        value: index.to_be_bytes().to_vec(),
    }
}
fn push(io: &mut Memory, builder: &mut Builder, index: u64, flush: bool) -> Result<()> {
    let row = record(index);
    builder.push(io, row.key, row.value)?;
    if flush {
        builder.flush(io)?;
    }
    Ok(())
}
fn reopen(builder: &Builder) -> Result<Builder> {
    let raw = serde_json::to_vec(builder).map_err(|e| e.to_string())?;
    serde_json::from_slice(&raw).map_err(|e| e.to_string())
}
fn check_tree(io: &mut Memory, root: Option<&TreeRef>, count: u64) -> Result<()> {
    require(
        root.is_none() == (count == 0),
        "guard empty-tree shape differs",
    )?;
    if let Some(root) = root {
        require(
            root.count == count && root.first == key(0) && root.last == key(count - 1),
            "guard completed summary differs",
        )?;
    }
    let mut next = 0;
    visit(io, root, &mut |actual| {
        require(
            *actual == record(next),
            "guard traversal record/order differs",
        )?;
        next += 1;
        Ok(())
    })?;
    require(next == count, "guard traversal count differs")?;
    require(
        floor(io, root, &0u64.to_be_bytes())?.is_none()
            && get(io, root, &1u64.to_be_bytes())?.is_none(),
        "guard lower-bound absence differs",
    )?;
    if count == 0 {
        return require(
            seek(io, root, None, false)?.is_none(),
            "guard empty seek differs",
        );
    }
    for index in [0, count / 2, count - 1] {
        let expected = record(index);
        require(
            get(io, root, &expected.key)? == Some(expected.value.clone())
                && seek(io, root, Some(&expected.key), false)? == Some(expected.clone())
                && floor(io, root, &expected.key)? == Some(expected.clone()),
            "guard exact lookup differs",
        )?;
        let next = (index + 1 < count).then(|| record(index + 1));
        require(
            seek(io, root, Some(&expected.key), true)? == next,
            "guard strict lookup differs",
        )?;
        let gap = ((index + 1) * 2 + 1).to_be_bytes();
        require(
            get(io, root, &gap)?.is_none() && floor(io, root, &gap)? == Some(expected),
            "guard gap lookup differs",
        )?;
    }
    Ok(())
}
fn fanout_case(count: u64) -> Result<()> {
    let mut io = Memory::default();
    let mut builder = Builder::default();
    for index in 0..count {
        push(&mut io, &mut builder, index, true)?;
    }
    builder.validate(&mut io)?;
    require(
        builder.record_count() == count,
        "guard builder count differs",
    )?;
    require(
        builder.last_record(&mut io)? == count.checked_sub(1).map(record),
        "guard frontier last record differs",
    )?;
    let mut resumed = reopen(&builder)?;
    resumed.validate(&mut io)?;
    let root = builder.finish(&mut io)?;
    check_tree(&mut io, root.as_ref(), count)?;
    let expected_height = match count {
        0 | 1 => 0,
        2..=64 => 1,
        65..=4096 => 2,
        _ => 3,
    };
    if let Some(root) = &root {
        require(
            root.height == expected_height,
            "guard forced-leaf height differs",
        )?;
        // Completion is retained as its own artifact, not a closed packing state.
        let raw = serde_json::to_vec(root).map_err(|e| e.to_string())?;
        let retained: TreeRef = serde_json::from_slice(&raw).map_err(|e| e.to_string())?;
        check_tree(&mut io, Some(&retained), count)?;
    }
    rejected(
        builder.validate(&mut io),
        "guard accepted a closed checkpoint",
    )?;
    let writes = io.writes;
    rejected(builder.finish(&mut io), "guard allowed repeated finish")?;
    rejected(
        push(&mut io, &mut builder, count, false),
        "guard appended to closed state",
    )?;
    require(
        io.writes == writes,
        "guard closed-state operation wrote a block",
    )?;

    // Resume both complete frontier nodes and one pending record, then append.
    push(&mut io, &mut resumed, count, false)?;
    resumed.validate(&mut io)?;
    let mut resumed = reopen(&resumed)?;
    resumed.validate(&mut io)?;
    require(
        resumed.last_record(&mut io)? == Some(record(count)),
        "guard pending last record differs",
    )?;
    push(&mut io, &mut resumed, count + 1, false)?;
    resumed.validate(&mut io)?;
    let root = resumed.finish(&mut io)?;
    check_tree(&mut io, root.as_ref(), count + 2)
}
fn checkpoint_guards() -> Result<()> {
    let mut io = Memory::default();
    let mut baseline = Builder::default();
    for index in 0..65 {
        push(&mut io, &mut baseline, index, true)?;
    }
    push(&mut io, &mut baseline, 65, false)?;
    baseline.validate(&mut io)?;

    for last in [None, Some(key(64)), Some(key(66))] {
        let mut bad = baseline.clone();
        bad.last = last;
        rejected(
            bad.validate(&mut io),
            "guard accepted an incorrect checkpoint last key",
        )?;
    }
    let mut bad = baseline.clone();
    bad.records += 1;
    rejected(
        bad.validate(&mut io),
        "guard accepted wrong checkpoint record count",
    )?;
    let mut bad = baseline.clone();
    bad.pending_bytes -= 1;
    rejected(
        bad.validate(&mut io),
        "guard accepted wrong pending byte count",
    )?;
    let mut bad = baseline.clone();
    bad.pending[0].key = key(64);
    bad.last = Some(key(64));
    rejected(
        bad.validate(&mut io),
        "guard accepted overlapping pending records",
    )?;

    let carried = load(&mut io, &baseline.levels[1][0])?;
    let Node::Branch(prefix) = &carried.inner.node else {
        return Err(fail("guard expected the first carried branch"));
    };
    let mut bad = baseline.clone();
    bad.levels[0][0] = prefix[0].clone();
    rejected(
        bad.validate(&mut io),
        "guard accepted cross-level range overlap",
    )?;
    let later_leaf = save(&mut io, Node::Leaf((1000..1064).map(record).collect()))?;
    let later_prefix = save(&mut io, Node::Branch(vec![later_leaf]))?;
    let mut bad = baseline.clone();
    bad.levels[1][0] = later_prefix;
    rejected(
        bad.validate(&mut io),
        "guard accepted cross-level range reversal",
    )?;
    let mut bad = baseline.clone();
    bad.levels[0][0].count += 1;
    bad.records += 1;
    rejected(
        bad.validate(&mut io),
        "guard trusted an incorrect authenticated summary",
    )?;

    let digest = baseline.levels[0][0].digest.clone();
    let original = io
        .blocks
        .remove(&digest)
        .ok_or_else(|| fail("guard body absent"))?;
    rejected(
        baseline.validate(&mut io),
        "guard resumed with a missing frontier body",
    )?;
    let mut corrupt = original.clone();
    corrupt[0] ^= 1;
    io.blocks.insert(digest.clone(), corrupt);
    rejected(
        baseline.validate(&mut io),
        "guard resumed with a corrupt frontier body",
    )?;
    io.blocks.insert(digest, original);
    baseline.validate(&mut io)?;

    let mut incompatible = Builder::default();
    incompatible.profile = "rhx-immutable-content-v1".into();
    let writes = io.writes;
    rejected(
        incompatible.validate(&mut io),
        "guard accepted incompatible checkpoint",
    )?;
    rejected(
        incompatible.finish(&mut io),
        "guard finished incompatible checkpoint",
    )?;
    rejected(
        push(&mut io, &mut incompatible, 0, false),
        "guard appended incompatible checkpoint",
    )?;
    require(
        io.writes == writes,
        "guard incompatible checkpoint wrote a block",
    )?;
    let mut unknown = serde_json::to_value(&baseline).map_err(|e| e.to_string())?;
    unknown
        .as_object_mut()
        .ok_or_else(|| fail("guard checkpoint is not object"))?
        .insert("unrecognized".into(), serde_json::json!(true));
    require(
        serde_json::from_value::<Builder>(unknown).is_err(),
        "guard checkpoint accepted an unknown field",
    )?;
    Ok(())
}
fn write_and_read_guards() -> Result<()> {
    let mut io = Memory::default();
    let a = save(&mut io, Node::Leaf(vec![record(0)]))?;
    let b = save(&mut io, Node::Leaf(vec![record(1)]))?;
    let a_branch = save(&mut io, Node::Branch(vec![a.clone()]))?;
    let writes = io.writes;
    for bad in [
        Node::Leaf(vec![Record {
            key: Vec::new(),
            value: Vec::new(),
        }]),
        Node::Leaf(vec![record(0), record(0)]),
        Node::Branch(vec![b.clone(), a.clone()]),
        Node::Branch(vec![a_branch, b.clone()]),
    ] {
        rejected(save(&mut io, bad), "guard wrote an invalid local node")?;
    }
    require(
        io.writes == writes,
        "guard invalid local node had write effects",
    )?;
    let mut malformed = a.clone();
    malformed.digest.clear();
    rejected(
        seek(
            &mut io,
            Some(&malformed),
            Some(&u64::MAX.to_be_bytes()),
            false,
        ),
        "guard malformed reference produced early absence",
    )?;
    rejected(
        floor(&mut io, Some(&malformed), &0u64.to_be_bytes()),
        "guard malformed reference produced early floor absence",
    )?;

    // A tiny unary chain reaches the format's height boundary without an
    // exponentially large fixture. Exhaustion must be detected before write.
    let mut high_a = a;
    let mut high_b = b;
    for _ in 0..MAX_HEIGHT {
        high_a = save(&mut io, Node::Branch(vec![high_a]))?;
        high_b = save(&mut io, Node::Branch(vec![high_b]))?;
    }
    let mut builder = Builder::default();
    builder.levels = vec![Vec::new(); MAX_HEIGHT as usize + 1];
    builder.levels[MAX_HEIGHT as usize] = vec![high_a, high_b];
    builder.records = 2;
    builder.last = Some(key(1));
    builder.validate(&mut io)?;
    let writes = io.writes;
    rejected(
        builder.finish(&mut io),
        "guard exceeded maximum tree height",
    )?;
    require(
        io.writes == writes,
        "guard height exhaustion had write effects",
    )
}
pub(super) fn run() -> Result<()> {
    // 4097 exercises an empty intermediate frontier level; 4161 exercises
    // simultaneous partial frontiers at levels 2, 1 and 0. Cases release their
    // in-memory block stores before the next case; values are eight bytes.
    for count in [0, 1, 63, 64, 65, 4097, 4161] {
        fanout_case(count)?;
    }
    checkpoint_guards()?;
    write_and_read_guards()?;
    let mut io = Memory::default();
    let mut json = JsonBuilder::default();
    json.append(&mut io, 0, b"{}")?;
    json.finish(&mut io)?;
    let before = serde_json::to_vec(&json).map_err(|e| e.to_string())?;
    let writes = io.writes;
    rejected(
        json.append(&mut io, 2, b" "),
        "guard appended a partial chunk after JSON completion",
    )?;
    rejected(json.finish(&mut io), "guard completed JSON twice")?;
    require(
        io.writes == writes && serde_json::to_vec(&json).map_err(|e| e.to_string())? == before,
        "guard completed JSON builder changed after rejection",
    )
}
