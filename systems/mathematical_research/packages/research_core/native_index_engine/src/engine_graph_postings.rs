//! Read-only physical and chronological graph frontiers for immutable posting
//! runs. A selected storage page has no outgoing scientific/content references;
//! leaf values and merge membership are checked by the posting-role verifier.
use super::*;
use crate::posting_segments::Segments;

pub(super) fn roles(manifest: &Manifest) -> Result<Option<[(&'static str, &Segments); 3]>> {
    let ordinary = manifest.ordinary_posting_segments.as_ref();
    let temporal = manifest
        .temporal
        .as_ref()
        .and_then(|t| t.posting_segments.as_ref());
    match (ordinary, temporal) {
        (None, None) => Ok(None),
        (Some(o), Some(t)) => {
            if o.current.latest_cut() != t.changes.latest_cut()
                || o.events.latest_cut() != t.changes.latest_cut()
                || o.current.base_cut() != t.changes.base_cut()
                || o.events.base_cut() != t.changes.base_cut()
            {
                return Err("ordinary and temporal posting run horizons do not agree".into());
            }
            Ok(Some([
                ("current", &o.current),
                ("events", &o.events),
                ("temporal", &t.changes),
            ]))
        }
        _ => Err("posting domains are incomplete".into()),
    }
}
fn groups(manifest: &Manifest) -> Result<[(&'static str, Vec<&pages::Root>); 3]> {
    let [a, b, c] = roles(manifest)?.ok_or("versioned posting root inventory absent")?;
    Ok([
        (a.0, a.1.audit_roots()?),
        (b.0, b.1.audit_roots()?),
        (c.0, c.1.audit_roots()?),
    ])
}
pub(super) fn summary(manifest: &Manifest) -> Result<Option<Value>> {
    if roles(manifest)?.is_none() {
        return Ok(None);
    }
    let g = groups(manifest)?;
    let n = g.iter().map(|(_, v)| v.len()).sum::<usize>();
    let temporal = manifest
        .temporal
        .as_ref()
        .unwrap()
        .posting_segments
        .as_ref()
        .unwrap();
    Ok(Some(
        json!({"contract":1,"base_cut":temporal.base_cut,"root_count":n}),
    ))
}
fn split(role: &str) -> Option<(&str, usize)> {
    let rest = role.strip_prefix("posting_")?;
    let (domain, index) = rest.split_once('_')?;
    if !matches!(domain, "current" | "events" | "temporal") {
        return None;
    }
    let i: usize = index.parse().ok()?;
    if i.to_string() != index {
        return None;
    }
    Some((domain, i))
}
pub(super) fn root<'a>(manifest: &'a Manifest, role: &str) -> Result<Option<&'a pages::Root>> {
    let Some((domain, i)) = split(role) else {
        return Ok(None);
    };
    let g = groups(manifest)?;
    let group = g.iter().find(|(name, _)| *name == domain).unwrap();
    Ok(Some(
        *group
            .1
            .get(i)
            .ok_or("segment root not declared in manifest")?,
    ))
}
pub(super) fn is_role(name: &str) -> bool {
    split(name).is_some()
}

pub(super) fn root_page(manifest: &Manifest, request: &Request) -> Result<Value> {
    let g = groups(manifest)?;
    let total = g.iter().map(|(_, v)| v.len()).sum::<usize>();
    if request.cursor > total {
        return Err("posting root cursor is past end".into());
    }
    let mut out = Vec::new();
    let mut used = 256usize;
    for (role, root) in g
        .iter()
        .flat_map(|(d, rs)| {
            rs.iter()
                .enumerate()
                .map(move |(i, r)| (format!("posting_{d}_{i}"), *r))
        })
        .skip(request.cursor)
        .take(request.limit)
    {
        pages::validate_root(root)?;
        if root.id >= manifest.next_page {
            return Err("posting root exceeds allocated page range".into());
        }
        let reference = root_ref(&role, root);
        let n = encode(&reference)?.len() + 2;
        if used + n > request.byte_limit {
            if out.is_empty() {
                return Err("one posting root exceeds graph byte budget".into());
            }
            break;
        }
        used += n;
        out.push(reference);
    }
    let next = request.cursor + out.len();
    let done = next == total;
    Ok(
        json!({"contract":CONTRACT,"rows":out,"total":total,"done":done,"next_cursor":if done{Value::Null}else{json!(next)},"complete_graph":false,"source_relation":false}),
    )
}
fn logical_mutation(name: &str, k: &[u8], c: u64, raw_value: Option<&[u8]>) -> Result<Value> {
    let parts = if name == "temporal" {
        if k.len() <= 8 {
            return Err("temporal posting key is too short".into());
        }
        let term = u64::from_be_bytes(k[..8].try_into().unwrap());
        let owner = model::decode_key(&k[8..])?;
        if term == 0 || owner.len() != 1 || !owner[0].is_string() {
            return Err("malformed temporal graph key".into());
        }
        vec![json!(term), owner[0].clone()]
    } else {
        model::decode_key(k)?
    };
    if name == "current" && (parts.len() != 7 || parts.iter().any(|p| !p.is_string()))
        || name == "events"
            && (parts.len() != 8
                || parts[..7].iter().any(|p| !p.is_string())
                || !natural(&parts[7]))
    {
        return Err("posting history logical key shape differs".into());
    }
    let v = if name == "temporal" {
        raw_value
            .map(|raw| {
                if raw.len() == 32 {
                    Ok(Value::String(hex(raw)))
                } else {
                    Err("bad temporal posting digest extent".to_string())
                }
            })
            .transpose()?
    } else {
        raw_value.map(crate::strict_json::value).transpose()?
    };
    if name != "temporal"
        && v.as_ref()
            .is_some_and(|v| !v.is_boolean() || (name == "current" && v != true))
    {
        return Err("posting history logical value differs".into());
    }
    Ok(json!({"key":parts,"cut":c,"value":v}))
}

pub(super) fn physical_mutation(
    io: &mut ReadIo,
    manifest: &Manifest,
    role: &str,
    physical_key: &[u8],
    physical_value: &[u8],
) -> Result<Option<Value>> {
    let (domain, ordinal) = split(role).ok_or("invalid physical posting root role")?;
    let domains = roles(manifest)?.ok_or("posting history absent from manifest")?;
    let segments = domains
        .into_iter()
        .find(|(name, _)| *name == domain)
        .ok_or("unknown physical posting domain")?
        .1;
    segments
        .graph_member(io, ordinal, physical_key, physical_value)?
        .map(|(key, cut, value)| logical_mutation(domain, &key, cut, value.as_deref()))
        .transpose()
}
pub(super) fn history_page(
    io: &mut ReadIo,
    manifest: &Manifest,
    request: &Request,
) -> Result<Value> {
    let name = request
        .role
        .as_deref()
        .ok_or("posting history role absent")?;
    let roles = roles(manifest)?.ok_or("posting history is unavailable on this profile")?;
    let segments = roles
        .into_iter()
        .find(|(d, _)| *d == name)
        .ok_or("unknown ordinary posting history role")?
        .1;
    let mut after = match request.after.as_ref() {
        None | Some(Value::Null) => None,
        Some(a) => {
            let a = a
                .as_array()
                .filter(|a| a.len() == 2)
                .ok_or("invalid posting history cursor")?;
            let key = a[0]
                .as_array()
                .ok_or("posting history cursor key is not a tuple")?;
            let cut = a[1]
                .as_u64()
                .filter(|c| *c > segments.base_cut() && *c <= segments.latest_cut())
                .ok_or("posting history cursor outside scientific horizon")?;
            let encoded = if name == "temporal" {
                if key.len() != 2 || key[1].as_str().is_none() {
                    return Err("invalid temporal graph cursor".into());
                }
                let id = key[0]
                    .as_u64()
                    .filter(|id| *id > 0)
                    .ok_or("invalid temporal graph cursor term")?;
                let mut v = id.to_be_bytes().to_vec();
                v.extend(model::encode_key(&key[1..])?);
                v
            } else {
                model::encode_key(key)?
            };
            Some((encoded, cut))
        }
    };
    let mut rows = Vec::new();
    let mut bytes = 256usize;
    let mut last = None;
    loop {
        let Some((k, c, v)) =
            segments.history_seek(io, after.as_ref().map(|(k, c)| (k.as_slice(), *c)), true)?
        else {
            return Ok(
                json!({"contract":CONTRACT,"rows":rows,"done":true,"next_after":null,"complete_graph":false,"source_relation":false}),
            );
        };
        let row = logical_mutation(name, &k, c, v.as_deref())?;
        let cursor = json!([row.get("key").ok_or("mutation key absent")?, c]);
        let n = encode(&row)?.len() + 2;
        if rows.len() == request.limit || bytes + n + encode(&cursor)?.len() > request.byte_limit {
            if rows.is_empty() {
                return Err("one posting-history row exceeds graph byte budget".into());
            }
            break;
        }
        bytes += n;
        rows.push(row);
        last = Some(cursor);
        after = Some((k, c));
    }
    Ok(
        json!({"contract":CONTRACT,"rows":rows,"done":false,"next_after":last,"complete_graph":false,"source_relation":false}),
    )
}
