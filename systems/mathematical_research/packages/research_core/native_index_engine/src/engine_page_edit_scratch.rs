//! Private spill transport for one coalesced ordinary-page mutation.
//!
//! Uses the existing Store-owned TEMP table, not a second durable index or a
//! process cache. Prepared statements and their bindings end with this call.
//! Only the final authenticated pages escape; every error poisons the enclosing
//! stage and requires the ordinary Store transaction's complete rollback.
use super::{pages, Bind, Db, Result, View};
use crate::sql::Statement;

const NAMESPACE: &[u8] = b"save.apply.page-edit";
const MAX_RECORD: usize = pages::MAX_EDIT_SCRATCH_BYTES;

#[derive(Clone, Copy)]
#[repr(usize)]
enum Template { Get, Put, Clear, Empty }
impl Template {
    fn sql(self) -> &'static str {
        match self {
            Self::Get => "SELECT length(value),value FROM temp.rhx_save_scratch WHERE namespace=? AND key=?",
            Self::Put => "INSERT OR REPLACE INTO temp.rhx_save_scratch(namespace,key,value) VALUES(?,?,?)",
            Self::Clear => "DELETE FROM temp.rhx_save_scratch WHERE namespace=?",
            Self::Empty => "SELECT 1 FROM temp.rhx_save_scratch WHERE namespace=? LIMIT 1",
        }
    }
}
pub(super) struct Scratch {
    db: Db,
    statements: [Option<Statement>; 4],
}
impl Scratch {
    pub(super) fn new(db: Db) -> Self { Self { db, statements: Default::default() } }
    fn run<T>(&mut self, view: &mut View<'_>, template: Template,
        operation: impl FnOnce(&mut Statement) -> Result<T>) -> Result<T> {
        let result = (|| {
            if self.db.0 != view.db.0 || !view.overlay || !self.db.in_transaction() {
                return Err("page edit scratch is outside its exact active writer transaction".into());
            }
            let slot = &mut self.statements[template as usize];
            if slot.is_none() {
                *slot = Some(self.db.prepare_unbound(template.sql())?);
                view.count("ordinary_edit_scratch_statement_prepares", 1);
            } else { view.count("ordinary_edit_scratch_statement_reuses", 1); }
            let statement = slot.as_mut().unwrap();
            let result = operation(statement);
            let reset = statement.reset_and_clear();
            match (result, reset) {
                (Err(error), _) | (Ok(_), Err(error)) => Err(error),
                (Ok(value), Ok(())) => Ok(value),
            }
        })();
        if result.is_err() { self.statements = Default::default(); }
        result
    }
}
fn key_check(key: &[u8]) -> Result<()> {
    if key.len() != 8 { return Err("page edit scratch key is not a fixed draft identity".into()); }
    Ok(())
}
impl<'a> pages::EditScratch<View<'a>> for Scratch {
    fn get(&mut self, view: &mut View<'a>, key: &[u8]) -> Result<Option<Vec<u8>>> {
        key_check(key)?;
        let value = self.run(view, Template::Get, |q| {
            q.rebind(&[Bind::Blob(NAMESPACE), Bind::Blob(key)])?;
            if !q.step()? { return Ok(None); }
            let length = q.integer(0)?;
            if length > MAX_RECORD as u64 { return Err("page edit scratch record exceeds its envelope".into()); }
            let value = q.blob(1)?;
            if value.len() as u64 != length || q.step()? { return Err("page edit scratch row differs".into()); }
            Ok(Some(value))
        })?;
        if let Some(value) = &value {
            view.count("ordinary_edit_scratch_rows_read", 1);
            view.count("ordinary_edit_scratch_bytes_read", value.len() as u64);
        }
        Ok(value)
    }
    fn put(&mut self, view: &mut View<'a>, key: &[u8], value: &[u8]) -> Result<()> {
        key_check(key)?;
        if value.len() > MAX_RECORD { return Err("page edit scratch record exceeds its envelope".into()); }
        self.run(view, Template::Put, |q| q.execute_exact(
            &[Bind::Blob(NAMESPACE), Bind::Blob(key), Bind::Blob(value)], 1))?;
        view.count("ordinary_edit_scratch_rows_written", 1);
        view.count("ordinary_edit_scratch_bytes_written", (key.len() + value.len()) as u64);
        Ok(())
    }
    fn clear(&mut self, view: &mut View<'a>) -> Result<()> {
        self.run(view, Template::Clear, |q| q.execute(&[Bind::Blob(NAMESPACE)]))
    }
    fn is_empty(&mut self, view: &mut View<'a>) -> Result<bool> {
        self.run(view, Template::Empty, |q| {
            q.rebind(&[Bind::Blob(NAMESPACE)])?;
            Ok(!q.step()?)
        })
    }
}
