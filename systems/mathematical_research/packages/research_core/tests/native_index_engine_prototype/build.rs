fn main() {
    println!("cargo:rerun-if-changed=sqlite_shim.c");
    cc::Build::new()
        .file("sqlite_shim.c")
        .std("c11")
        .warnings(true)
        .compile("rh_index_engine_sqlite_shim");
}
