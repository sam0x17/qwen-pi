use std::{env, fs, path::Path};

fn collect(root: &Path, dir: &Path, files: &mut Vec<String>) {
    for entry in fs::read_dir(dir).expect("read asset directory") {
        let path = entry.expect("asset entry").path();
        if path.is_dir() {
            if path.file_name().unwrap() != "__pycache__" {
                collect(root, &path, files);
            }
        } else if matches!(
            path.extension().and_then(|s| s.to_str()),
            Some("sh" | "py" | "json" | "txt" | "ts" | "mjs")
        ) {
            files.push(
                path.strip_prefix(root)
                    .unwrap()
                    .to_str()
                    .unwrap()
                    .replace('\\', "/"),
            );
        }
    }
}

fn main() {
    let root = env::var("CARGO_MANIFEST_DIR").unwrap();
    let root = Path::new(&root);
    let mut files = vec!["pi.sh".to_owned()];
    for dir in ["scripts", "config", "pi", "browser"] {
        println!("cargo:rerun-if-changed={dir}");
        collect(root, &root.join(dir), &mut files);
    }
    println!("cargo:rerun-if-changed=pi.sh");
    files.sort();
    // A deterministic cache identifier, not a security digest. Extraction also
    // compares every installed byte with the assets embedded in this binary.
    let mut hash: u64 = 0xcbf29ce484222325;
    let mut generated = String::from("pub const ASSETS: &[(&str, &[u8])] = &[\n");
    for file in files {
        let content = fs::read(root.join(&file)).unwrap();
        for byte in file.bytes().chain([0]).chain(content) {
            hash ^= u64::from(byte);
            hash = hash.wrapping_mul(0x100000001b3);
        }
        generated.push_str(&format!(
            "({file:?}, include_bytes!(concat!(env!(\"CARGO_MANIFEST_DIR\"), \"/{file}\"))),\n"
        ));
    }
    generated.push_str("];\n");
    generated.push_str(&format!(
        "pub const ASSET_ID: &str = \"{}-{hash:016x}\";\n",
        env::var("CARGO_PKG_VERSION").unwrap()
    ));
    fs::write(
        Path::new(&env::var("OUT_DIR").unwrap()).join("assets.rs"),
        generated,
    )
    .unwrap();
}
