//! Retained construction closure and separately invoked small publication.
//!
//! The owning engine rejects an outstanding online stage before dispatch. Core
//! binds source identity, scientific cut, code and format to one job digest and
//! owns immutable-run admission. Requests name durable component scopes, never
//! page roots, dictionary allocators, native generations or qualification claims.
//! Twenty fixed completion receipts are re-read at seal/publication. This is not
//! the independent resumable graph/source verifier and never invokes that audit.

use super::*;
use crate::{
    bulk_assembly::{self, CompletedComponent, DictionaryContext},
    bulk_dictionary::DictionaryKind,
    compact_dictionary::{CompactState, IdDictionary},
};

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Role {
    Current,
    Events,
    Heads,
    Occurrences,
    Ordinary,
    OwnerByDigest,
    OwnerById,
    OwnerFull,
    TargetByDigest,
    TargetById,
    TargetFull,
    TermByCanonical,
    TermById,
    OwnerReduction,
    TargetReduction,
    TermReduction,
    Temporal,
    SourceClosure,
    EndpointClosure,
    ReferenceClosure,
}
const REQUIRED: [Role; 20] = [
    Role::Current,
    Role::Events,
    Role::Heads,
    Role::Occurrences,
    Role::Ordinary,
    Role::OwnerByDigest,
    Role::OwnerById,
    Role::OwnerFull,
    Role::TargetByDigest,
    Role::TargetById,
    Role::TargetFull,
    Role::TermByCanonical,
    Role::TermById,
    Role::OwnerReduction,
    Role::TargetReduction,
    Role::TermReduction,
    Role::Temporal,
    Role::SourceClosure,
    Role::EndpointClosure,
    Role::ReferenceClosure,
];
const NATIVE_ROLES: [(Role, &str); 5] = [
    (Role::Current, "current"),
    (Role::Events, "events"),
    (Role::Heads, "heads"),
    (Role::Occurrences, "occurrences"),
    (Role::Ordinary, "ordinary"),
];
const DICTIONARY_ROLES: [Role; 11] = [
    Role::OwnerByDigest,
    Role::OwnerById,
    Role::OwnerFull,
    Role::TargetByDigest,
    Role::TargetById,
    Role::TargetFull,
    Role::TermByCanonical,
    Role::TermById,
    Role::OwnerReduction,
    Role::TargetReduction,
    Role::TermReduction,
];

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Receipt {
    scope: Vec<u8>,
    completion_digest: String,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Seal {
    manifest: Manifest,
    descriptor: Descriptor,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Closure {
    profile: String,
    project_id: String,
    cut: u64,
    components: BTreeMap<Role, Receipt>,
    sealed: Option<Seal>,
    published: bool,
}
#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Initialize {
        scope: Vec<u8>,
        binding: [u8; 32],
        project_id: String,
        cut: u64,
    },
    Register {
        scope: Vec<u8>,
        binding: [u8; 32],
        role: Role,
        component_scope: Vec<u8>,
    },
    Seal {
        scope: Vec<u8>,
        binding: [u8; 32],
    },
    Publish {
        scope: Vec<u8>,
        binding: [u8; 32],
    },
    Inspect {
        scope: Vec<u8>,
        binding: [u8; 32],
    },
    DictionaryContext {
        scope: Vec<u8>,
        binding: [u8; 32],
    },
}

/// No Deserialize: these are obtained only from typed native completions.
#[derive(Clone, Debug, Serialize)]
enum Part {
    Ordinary(Option<pages::Root>),
    Dictionary {
        kind: DictionaryKind,
        next_id: u64,
        unique_records: u64,
    },
    Temporal {
        context: DictionaryContext,
        tree: crate::temporal::Tree,
    },
    Source(u64),
    Endpoints(u64),
    References(u64),
}

fn fail(message: &str) -> String {
    rejection("invalid_cursor", message)
}
fn rejection(reason: &str, message: &str) -> String {
    format!("native operation=rebuild_manifest reason={reason}; rhx rebuild manifest: {message}")
}
fn valid_scope(scope: &[u8]) -> Result<()> {
    if scope.is_empty() || scope.len() > 128 {
        return Err(rejection(
            "invalid_format",
            "scope must be a nonempty bounded job namespace",
        ));
    }
    Ok(())
}
fn mutation(db: Db) -> Result<()> {
    if !db.in_transaction() {
        return Err(fail("caller transaction required"));
    }
    Ok(())
}
fn unpublished(db: Db) -> Result<()> {
    let mut q = db.prepare("SELECT 1 FROM main.rhx_index_meta LIMIT 1", &[])?;
    if q.step()? {
        return Err(fail(
            "fresh-target publication cannot replace an existing manifest",
        ));
    }
    Ok(())
}
fn read(db: Db, profile: &str, scope: &[u8], binding: &[u8; 32]) -> Result<Closure> {
    valid_scope(scope)?;
    let mut q = db.prepare(
        "SELECT binding,state FROM main.rhx_bulk_manifest WHERE scope=?",
        &[Bind::Blob(scope)],
    )?;
    if !q.step()? || q.blob(0)? != binding {
        return Err(rejection(
            "binding_mismatch",
            "closure absent or job binding differs",
        ));
    }
    let closure: Closure = decode(&q.blob(1)?)?;
    if q.step()?
        || closure.profile != profile
        || closure.project_id.is_empty()
        || closure.cut > i64::MAX as u64
        || (closure.published && closure.sealed.is_none())
    {
        return Err(fail("closure profile/project/cut/state differs"));
    }
    drop(q);
    if closure.published {
        let seal = closure.sealed.as_ref().unwrap();
        let mut meta = db.prepare(
            "SELECT manifest,next_page FROM main.rhx_index_meta WHERE singleton=1",
            &[],
        )?;
        if !meta.step()?
            || meta.blob(0)? != encode(&seal.manifest)?
            || meta.integer(1)? != seal.manifest.next_page
            || meta.step()?
        {
            return Err(fail(
                "published closure differs from actual retained manifest",
            ));
        }
    }
    Ok(closure)
}
fn write(db: Db, scope: &[u8], binding: &[u8; 32], closure: &Closure) -> Result<()> {
    mutation(db)?;
    db.execute_exact(
        "UPDATE main.rhx_bulk_manifest SET state=? WHERE scope=? AND binding=?",
        &[
            Bind::Blob(&encode(closure)?),
            Bind::Blob(scope),
            Bind::Blob(binding),
        ],
        1,
    )
}
fn completed(
    db: Db,
    profile: &str,
    role: Role,
    scope: &[u8],
    binding: &[u8; 32],
    assembly: Option<&crate::bulk_packed::Shared>,
) -> Result<Part> {
    valid_scope(scope)?;
    match role {
        Role::OwnerReduction | Role::TargetReduction | Role::TermReduction => {
            let result =
                super::rebuild::completed_dictionary(db, profile, scope, binding, assembly)?;
            let expected = match role {
                Role::OwnerReduction => DictionaryKind::Owner,
                Role::TargetReduction => DictionaryKind::Target,
                _ => DictionaryKind::Term,
            };
            let first = if expected == DictionaryKind::Target {
                2
            } else {
                1
            };
            if result.kind != expected
                || result.unique_records.checked_add(first) != Some(result.next_id)
            {
                return Err(fail("dictionary completion kind/allocator differs"));
            }
            Ok(Part::Dictionary {
                kind: result.kind,
                next_id: result.next_id,
                unique_records: result.unique_records,
            })
        }
        Role::SourceClosure | Role::EndpointClosure | Role::ReferenceClosure => {
            use super::rebuild::ReductionCompletion;
            match (
                role,
                super::rebuild::completed_reduction(db, profile, scope, binding, assembly)?,
            ) {
                (Role::SourceClosure, ReductionCompletion::Source { sources }) => {
                    Ok(Part::Source(sources))
                }
                (Role::EndpointClosure, ReductionCompletion::Endpoints { sources }) => {
                    Ok(Part::Endpoints(sources))
                }
                (Role::ReferenceClosure, ReductionCompletion::References { blobs }) => {
                    Ok(Part::References(blobs))
                }
                _ => Err(fail("source/endpoint/reference completion kind differs")),
            }
        }
        Role::Temporal => match bulk_assembly::completed(db, profile, scope, binding, assembly)? {
            CompletedComponent::Temporal { context, tree } => Ok(Part::Temporal { context, tree }),
            _ => Err(fail("temporal role requires completed temporal cursor")),
        },
        _ => match bulk_assembly::completed(db, profile, scope, binding, assembly)? {
            CompletedComponent::Ordinary { root } => Ok(Part::Ordinary(root)),
            _ => Err(fail("ordinary role requires completed ordinary cursor")),
        },
    }
}
fn parts(
    db: Db,
    profile: &str,
    binding: &[u8; 32],
    closure: &Closure,
    assembly: Option<&crate::bulk_packed::Shared>,
) -> Result<BTreeMap<Role, Part>> {
    if closure.components.keys().copied().collect::<BTreeSet<_>>() != REQUIRED.into_iter().collect()
    {
        return Err(fail("all twenty exact component roles are required"));
    }
    selected_parts(db, profile, binding, closure, &REQUIRED, assembly)
}
fn selected_parts(
    db: Db,
    profile: &str,
    binding: &[u8; 32],
    closure: &Closure,
    roles: &[Role],
    assembly: Option<&crate::bulk_packed::Shared>,
) -> Result<BTreeMap<Role, Part>> {
    let mut scopes = BTreeSet::new();
    let mut result = BTreeMap::new();
    for &role in roles {
        let receipt = closure
            .components
            .get(&role)
            .ok_or_else(|| fail("required component has not been registered"))?;
        if !scopes.insert(receipt.scope.clone()) {
            return Err(fail("one component scope cannot stand in for another role"));
        }
        let part = completed(db, profile, role, &receipt.scope, binding, assembly)?;
        if model::digest(&encode(&part)?) != receipt.completion_digest {
            return Err(rejection(
                "binding_mismatch",
                "registered component completion changed",
            ));
        }
        result.insert(role, part);
    }
    Ok(result)
}
fn root(parts: &BTreeMap<Role, Part>, role: Role) -> Result<Option<pages::Root>> {
    match parts.get(&role) {
        Some(Part::Ordinary(root)) => Ok(root.clone()),
        _ => Err(fail("required ordinary root is absent")),
    }
}
fn dictionary(parts: &BTreeMap<Role, Part>, role: Role) -> Result<(u64, u64)> {
    match parts.get(&role) {
        Some(Part::Dictionary {
            next_id,
            unique_records,
            ..
        }) => Ok((*next_id, *unique_records)),
        _ => Err(fail("required dictionary reduction is absent")),
    }
}
fn counted(root: &Option<pages::Root>, count: u64) -> Result<()> {
    if root.as_ref().map_or(0, |value| value.count) != count {
        return Err(fail("dictionary packed root count differs from reduction"));
    }
    Ok(())
}
fn by_id(root: &Option<pages::Root>, first: u64, next: u64, count: u64) -> Result<()> {
    counted(root, count)?;
    if count.checked_add(first) != Some(next) {
        return Err(fail("dictionary physical allocator differs from reduction"));
    }
    if let Some(root) = root {
        if root.first != first.to_be_bytes() || root.last != (next - 1).to_be_bytes() {
            return Err(fail("dictionary by-ID fences differ from allocated range"));
        }
    }
    Ok(())
}

fn dictionary_context(parts: &BTreeMap<Role, Part>) -> Result<(DictionaryContext, u64)> {
    let (next_owner, owners) = dictionary(parts, Role::OwnerReduction)?;
    let (next_target, targets) = dictionary(parts, Role::TargetReduction)?;
    let (next_term, terms) = dictionary(parts, Role::TermReduction)?;
    let context = DictionaryContext {
        compact: CompactState {
            profile: crate::temporal_codec::PROFILE.into(),
            owners: IdDictionary {
                by_digest: root(parts, Role::OwnerByDigest)?,
                by_id: root(parts, Role::OwnerById)?,
                next_id: next_owner,
            },
            targets: IdDictionary {
                by_digest: root(parts, Role::TargetByDigest)?,
                by_id: root(parts, Role::TargetById)?,
                next_id: next_target,
            },
            terms_by_id: root(parts, Role::TermById)?,
        },
        owner_keys: root(parts, Role::OwnerFull)?,
        terms: root(parts, Role::TermByCanonical)?,
        targets: root(parts, Role::TargetFull)?,
    };
    counted(&context.compact.owners.by_digest, owners)?;
    counted(&context.owner_keys, owners)?;
    by_id(&context.compact.owners.by_id, 1, next_owner, owners)?;
    counted(&context.compact.targets.by_digest, targets)?;
    counted(&context.targets, targets)?;
    by_id(&context.compact.targets.by_id, 2, next_target, targets)?;
    counted(&context.terms, terms)?;
    by_id(&context.compact.terms_by_id, 1, next_term, terms)?;
    context.compact.check()?;
    Ok((context, next_term))
}

fn assemble(
    profile: &str,
    project_id: &str,
    cut: u64,
    next_page: u64,
    parts: &BTreeMap<Role, Part>,
    segmented: bool,
) -> Result<Manifest> {
    if profile.is_empty()
        || project_id.is_empty()
        || cut > i64::MAX as u64
        || next_page == 0
        || next_page > i64::MAX as u64
        || parts.keys().copied().collect::<BTreeSet<_>>() != REQUIRED.into_iter().collect()
    {
        return Err(fail("invalid complete construction binding/allocator"));
    }
    match (
        parts.get(&Role::SourceClosure),
        parts.get(&Role::EndpointClosure),
        parts.get(&Role::ReferenceClosure),
    ) {
        (Some(Part::Source(a)), Some(Part::Endpoints(b)), Some(Part::References(_))) if a == b => {}
        _ => {
            return Err(rejection(
                "invalid_source",
                "source and endpoint closure inventories disagree",
            ));
        }
    }
    let (context, next_term) = dictionary_context(parts)?;
    let (temporal_context, tree) = match parts.get(&Role::Temporal) {
        Some(Part::Temporal { context, tree }) => (context, tree),
        _ => return Err(fail("completed temporal component is absent")),
    };
    if encode(temporal_context)? != encode(&context)? || tree.latest_cut != cut {
        return Err(rejection(
            "binding_mismatch",
            "temporal construction used different dictionaries or scientific cut",
        ));
    }
    tree.config.check()?;
    if tree.directory.is_none() || tree.roots_at_cut.is_none() {
        return Err(fail(
            "completed temporal tree requires both authenticated directories",
        ));
    }
    let mut ids = BTreeSet::new();
    for part in parts.values() {
        if let Part::Ordinary(Some(root)) = part {
            check_root_identity(root, next_page, &mut ids)?;
        }
    }
    for root in [tree.directory.as_ref(), tree.roots_at_cut.as_ref()]
        .into_iter()
        .flatten()
    {
        check_root_identity(root, next_page, &mut ids)?;
    }
    if tree.current_root == 0 || tree.current_root >= next_page || !ids.insert(tree.current_root) {
        return Err(fail(
            "temporal current root aliases or exceeds the actual allocator",
        ));
    }
    let mut manifest = Manifest::empty(profile.into());
    manifest.next_page = next_page;
    for (role, name) in NATIVE_ROLES {
        manifest.roots.insert(name.into(), root(parts, role)?);
    }
    manifest.temporal = Some(TemporalState::from_bulk(
        project_id.into(),
        tree.clone(),
        context.terms,
        context.owner_keys,
        context.targets,
        next_term,
        context.compact,
    )?);
    if segmented {
        temporal_index::bind_rebuilt_postings(&mut manifest, cut)?;
    }
    manifest.check(&manifest.descriptor()?, profile)?;
    Ok(manifest)
}
fn check_root_identity(root: &pages::Root, next: u64, ids: &mut BTreeSet<u64>) -> Result<()> {
    pages::validate_root(root)?;
    if root.id >= next || !ids.insert(root.id) {
        return Err(fail(
            "top-level root aliases or exceeds the actual allocator",
        ));
    }
    Ok(())
}

struct RootReadback(Db, pages::PageFormat);
impl pages::PageIo for RootReadback {
    fn page_format(&self) -> pages::PageFormat { self.1 }
    fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        let mut q = self.0.prepare(
            "SELECT length(body),substr(body,1,?) FROM main.rhx_index_pages WHERE id=?",
            &[Bind::Int(pages::MAX_PAGE_BYTES as u64 + 1), Bind::Int(id)],
        )?;
        if !q.step()? || q.integer(0)? > pages::MAX_PAGE_BYTES as u64 {
            return Err(fail("completed root body absent or exceeds page envelope"));
        }
        let bytes = q.blob(1)?;
        if q.step()? {
            return Err(fail("duplicate completed page identity"));
        }
        Ok(bytes)
    }
    fn allocate(&mut self) -> Result<u64> {
        Err(fail("closure readback cannot allocate"))
    }
    fn put(&mut self, _: u64, _: Vec<u8>) -> Result<()> {
        Err(fail("closure readback cannot write"))
    }
    fn retire(&mut self, _: u64) -> Result<()> {
        Err(fail("closure readback cannot retire"))
    }
}
fn authenticate_roots(db: Db, page_format: pages::PageFormat, parts: &BTreeMap<Role, Part>) -> Result<()> {
    let mut io = RootReadback(db, page_format);
    for part in parts.values() {
        match part {
            Part::Ordinary(Some(root)) => {
                pages::audit_probe(&mut io, root)?;
            }
            Part::Temporal { tree, .. } => {
                for root in [tree.directory.as_ref(), tree.roots_at_cut.as_ref()]
                    .into_iter()
                    .flatten()
                {
                    pages::audit_probe(&mut io, root)?;
                }
                authenticate_current_root(&mut io, tree)?;
            }
            _ => {}
        }
    }
    Ok(())
}
fn authenticate_current_root<I: pages::PageIo + ?Sized>(
    io: &mut I,
    tree: &crate::temporal::Tree,
) -> Result<()> {
    use crate::temporal_codec::{self, Bound};
    let (_, selected) = pages::seek(
        io,
        tree.roots_at_cut.as_ref(),
        Some(&tree.latest_cut.to_be_bytes()),
        true,
        false,
    )?
    .ok_or_else(|| fail("current scientific cut has no authenticated root selection"))?;
    if selected != tree.current_root.to_be_bytes() {
        return Err(fail(
            "current root differs from authenticated scientific-cut selection",
        ));
    }
    let bytes =
        crate::temporal_directory::read_authenticated(io, &tree.directory, tree.current_root)?;
    let node = temporal_codec::decode(tree.current_root, &bytes, &tree.config)?;
    if node.lo != Bound::Minus
        || node.hi != Bound::Plus
        || node.born > tree.latest_cut
        || tree.latest_cut >= node.end
    {
        return Err(fail(
            "current temporal root does not cover full keyspace at the scientific cut",
        ));
    }
    Ok(())
}
fn actual_next_page(db: Db) -> Result<u64> {
    let mut q = db.prepare(
        "SELECT next_page FROM main.rhx_bulk_allocation WHERE singleton=1",
        &[],
    )?;
    if !q.step()? {
        return Err(fail("actual construction allocator absent"));
    }
    let next = q.integer(0)?;
    if q.step()? || next == 0 {
        return Err(fail("actual construction allocator invalid"));
    }
    Ok(next)
}
fn status(closure: &Closure) -> Value {
    json!({
        "components_registered":closure.components.len(),"components_required":REQUIRED.len(),
        "project_id":closure.project_id,"scientific_cut":closure.cut,
        "sealed":closure.sealed.is_some(),"published":closure.published,
        "descriptor":closure.sealed.as_ref().map(|seal| &seal.descriptor),
        "construction_complete":closure.published,"independent_qualification":"pending"
    })
}

pub(super) fn dispatch(
    db: Db,
    configured_profile: &str,
    page_format: pages::PageFormat,
    segmented: bool,
    request: Value,
    assembly: Option<crate::bulk_packed::Shared>,
) -> Result<Value> {
    if configured_profile.is_empty() {
        return Err(fail("projection is not configured"));
    }
    let request: Request = serde_json::from_value(request)
        .map_err(|e| rejection("invalid_format", &e.to_string()))?;
    match request {
        Request::Initialize {
            scope,
            binding,
            project_id,
            cut,
        } => {
            mutation(db)?;
            valid_scope(&scope)?;
            unpublished(db)?;
            if project_id.is_empty() || cut > i64::MAX as u64 {
                return Err(fail("invalid project/scientific cut"));
            }
            actual_next_page(db)?;
            db.execute("CREATE TABLE IF NOT EXISTS main.rhx_bulk_manifest(scope BLOB PRIMARY KEY,binding BLOB NOT NULL,state BLOB NOT NULL) WITHOUT ROWID", &[])?;
            let closure = Closure {
                profile: configured_profile.into(),
                project_id,
                cut,
                components: BTreeMap::new(),
                sealed: None,
                published: false,
            };
            db.execute_exact(
                "INSERT INTO main.rhx_bulk_manifest(scope,binding,state) VALUES(?,?,?)",
                &[
                    Bind::Blob(&scope),
                    Bind::Blob(&binding),
                    Bind::Blob(&encode(&closure)?),
                ],
                1,
            )?;
            Ok(status(&closure))
        }
        Request::Register {
            scope,
            binding,
            role,
            component_scope,
        } => {
            mutation(db)?;
            unpublished(db)?;
            let mut closure = read(db, configured_profile, &scope, &binding)?;
            if closure.sealed.is_some()
                || closure.published
                || closure.components.contains_key(&role)
                || component_scope == scope
                || closure
                    .components
                    .values()
                    .any(|r| r.scope == component_scope)
            {
                return Err(fail("closed/duplicate/aliased component registration"));
            }
            let part = completed(
                db,
                configured_profile,
                role,
                &component_scope,
                &binding,
                assembly.as_ref(),
            )?;
            closure.components.insert(
                role,
                Receipt {
                    scope: component_scope,
                    completion_digest: model::digest(&encode(&part)?),
                },
            );
            write(db, &scope, &binding, &closure)?;
            Ok(status(&closure))
        }
        Request::Seal { scope, binding } => {
            mutation(db)?;
            unpublished(db)?;
            let mut closure = read(db, configured_profile, &scope, &binding)?;
            if closure.published || closure.sealed.is_some() {
                return Err(fail("closure already sealed or published"));
            }
            let components = parts(
                db,
                configured_profile,
                &binding,
                &closure,
                assembly.as_ref(),
            )?;
            let manifest = assemble(
                configured_profile,
                &closure.project_id,
                closure.cut,
                actual_next_page(db)?,
                &components,
                segmented,
            )?;
            authenticate_roots(db, page_format, &components)?;
            let descriptor = manifest.descriptor()?;
            closure.sealed = Some(Seal {
                manifest,
                descriptor,
            });
            write(db, &scope, &binding, &closure)?;
            Ok(status(&closure))
        }
        Request::Publish { scope, binding } => {
            mutation(db)?;
            unpublished(db)?;
            let mut closure = read(db, configured_profile, &scope, &binding)?;
            if closure.published {
                return Err(fail("construction manifest already published"));
            }
            let seal = closure.sealed.as_ref().ok_or_else(|| {
                fail("seal must be a separate durable operation before publication")
            })?;
            let components = parts(
                db,
                configured_profile,
                &binding,
                &closure,
                assembly.as_ref(),
            )?;
            let manifest = assemble(
                configured_profile,
                &closure.project_id,
                closure.cut,
                actual_next_page(db)?,
                &components,
                segmented,
            )?;
            if encode(&manifest)? != encode(&seal.manifest)?
                || manifest.descriptor()? != seal.descriptor
            {
                return Err(fail("sealed construction or actual allocator changed"));
            }
            authenticate_roots(db, page_format, &components)?;
            db.execute_exact(
                "INSERT INTO main.rhx_index_meta(singleton,manifest,next_page) VALUES(1,?,?)",
                &[
                    Bind::Blob(&encode(&manifest)?),
                    Bind::Int(manifest.next_page),
                ],
                1,
            )?;
            closure.published = true;
            write(db, &scope, &binding, &closure)?;
            Ok(status(&closure))
        }
        Request::Inspect { scope, binding } => {
            Ok(status(&read(db, configured_profile, &scope, &binding)?))
        }
        Request::DictionaryContext { scope, binding } => {
            let closure = read(db, configured_profile, &scope, &binding)?;
            let components = selected_parts(
                db,
                configured_profile,
                &binding,
                &closure,
                &DICTIONARY_ROLES,
                assembly.as_ref(),
            )?;
            let (context, next_term) = dictionary_context(&components)?;
            let mut identities = BTreeSet::new();
            let next = actual_next_page(db)?;
            for part in components.values() {
                if let Part::Ordinary(Some(root)) = part {
                    check_root_identity(root, next, &mut identities)?;
                }
            }
            authenticate_roots(db, page_format, &components)?;
            Ok(
                json!({"context":context,"next_term":next_term,"components":DICTIONARY_ROLES.len(),"independent_qualification":"pending"}),
            )
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn page(id: u64, count: u64) -> pages::Root {
        pages::Root {
            id,
            digest: [id as u8; 32],
            count,
            first: vec![1],
            last: if count == 1 { vec![1] } else { vec![2] },
            height: 0,
        }
    }
    fn empty_parts(cut: u64) -> BTreeMap<Role, Part> {
        let context = DictionaryContext {
            compact: CompactState::default(),
            owner_keys: None,
            terms: None,
            targets: None,
        };
        REQUIRED
            .into_iter()
            .map(|role| {
                let part = match role {
                    Role::OwnerReduction => Part::Dictionary {
                        kind: DictionaryKind::Owner,
                        next_id: 1,
                        unique_records: 0,
                    },
                    Role::TargetReduction => Part::Dictionary {
                        kind: DictionaryKind::Target,
                        next_id: 2,
                        unique_records: 0,
                    },
                    Role::TermReduction => Part::Dictionary {
                        kind: DictionaryKind::Term,
                        next_id: 1,
                        unique_records: 0,
                    },
                    Role::Temporal => Part::Temporal {
                        context: context.clone(),
                        tree: crate::temporal::Tree {
                            config: Default::default(),
                            latest_cut: cut,
                            current_root: 1,
                            directory: Some(page(2, 1)),
                            roots_at_cut: Some(page(3, 1)),
                        },
                    },
                    Role::SourceClosure => Part::Source(0),
                    Role::EndpointClosure => Part::Endpoints(0),
                    Role::ReferenceClosure => Part::References(0),
                    _ => Part::Ordinary(None),
                };
                (role, part)
            })
            .collect()
    }
    #[test]
    fn generation_is_fresh_not_scientific_cut_and_manifest_reopens() {
        let manifest = assemble("profile", "project", 41, 4, &empty_parts(41), false).unwrap();
        assert_eq!(manifest.generation, 1);
        assert_eq!(manifest.next_page, 4);
        assert_eq!(manifest.roots.len(), 5);
        let reopened: Manifest = decode(&encode(&manifest).unwrap()).unwrap();
        reopened
            .check(&manifest.descriptor().unwrap(), "profile")
            .unwrap();
        assert!(
            reopened
                .check(&manifest.descriptor().unwrap(), "different")
                .is_err()
        );
    }
    #[test]
    fn missing_component_count_cut_context_and_allocator_are_rejected() {
        let mut p = empty_parts(4);
        p.remove(&Role::Current);
        assert!(assemble("p", "project", 4, 4, &p, false).is_err());
        p = empty_parts(4);
        p.insert(Role::EndpointClosure, Part::Endpoints(1));
        assert!(assemble("p", "project", 4, 4, &p, false).is_err());
        p = empty_parts(4);
        assert!(assemble("p", "project", 5, 4, &p, false).is_err());
        assert!(assemble("p", "project", 4, 3, &p, false).is_err());
        if let Part::Temporal { context, .. } = p.get_mut(&Role::Temporal).unwrap() {
            context.compact.owners.next_id = 2;
        }
        assert!(assemble("p", "project", 4, 4, &p, false).is_err());
        p = empty_parts(4);
        p.insert(Role::OwnerFull, Part::Ordinary(Some(page(4, 1))));
        assert!(assemble("p", "project", 4, 5, &p, false).is_err());
    }
    #[test]
    fn bulk_frozen_endpoint_keeps_all_predecessor_roots_and_pages() {
        let source = empty_parts(41);
        let old = assemble("old", "project", 41, 4, &source, false).unwrap();
        let next = assemble("new", "project", 41, 4, &source, true).unwrap();
        let temporal = next.temporal.as_ref().unwrap();
        let history = temporal.posting_segments.as_ref().unwrap();
        let ordinary = next.ordinary_posting_segments.as_ref().unwrap();
        assert_eq!(next.next_page, old.next_page);
        assert_eq!(encode(&next.roots).unwrap(), encode(&old.roots).unwrap());
        assert_eq!(encode(&temporal.tree).unwrap(), encode(&old.temporal.as_ref().unwrap().tree).unwrap());
        assert_eq!((history.base_cut, history.changes.base_cut(), ordinary.current.base_cut(), ordinary.events.base_cut()), (41,41,41,41));
    }

    #[test]
    fn roots_cannot_alias_across_roles_or_temporal_directory() {
        let mut p = empty_parts(4);
        p.insert(Role::Current, Part::Ordinary(Some(page(2, 1))));
        assert!(assemble("p", "project", 4, 5, &p, false).is_err());
        p.insert(Role::Current, Part::Ordinary(Some(page(4, 1))));
        p.insert(Role::Events, Part::Ordinary(Some(page(4, 1))));
        assert!(assemble("p", "project", 4, 5, &p, false).is_err());
    }
    #[test]
    fn target_reserved_identity_and_root_fences_are_not_invented() {
        let mut root = page(9, 2);
        root.first = 2u64.to_be_bytes().to_vec();
        root.last = 3u64.to_be_bytes().to_vec();
        assert!(by_id(&Some(root.clone()), 2, 4, 2).is_ok());
        assert!(by_id(&Some(root.clone()), 1, 3, 2).is_err());
        root.last = 4u64.to_be_bytes().to_vec();
        assert!(by_id(&Some(root), 2, 4, 2).is_err());
    }
    #[test]
    fn dictionary_context_does_not_require_temporal_or_final_roles() {
        let mut p = empty_parts(4);
        p.retain(|role, _| DICTIONARY_ROLES.contains(role));
        assert_eq!(p.len(), 11);
        let (context, next_term) = dictionary_context(&p).unwrap();
        assert_eq!(next_term, 1);
        assert_eq!(context.compact.owners.next_id, 1);
        assert_eq!(context.compact.targets.next_id, 2);
        assert!(context.terms.is_none());
        p.remove(&Role::TermById);
        assert!(dictionary_context(&p).is_err());
    }
}
