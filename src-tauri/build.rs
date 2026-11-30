use std::fs::File;
use std::io::{BufReader, Read};
use std::path::PathBuf;

fn main() {
    println!("cargo:rerun-if-changed=py-runtime/manifest.json");
    println!("cargo:rerun-if-changed=py-runtime/runtime-bundle.zip");

    let manifest_dir = PathBuf::from(
        std::env::var_os("CARGO_MANIFEST_DIR").expect("CARGO_MANIFEST_DIR must be set"),
    );
    let runtime_dir = manifest_dir.join("py-runtime");
    let manifest_path = runtime_dir.join("manifest.json");
    let bundle_zip_path = runtime_dir.join("runtime-bundle.zip");

    if manifest_path.is_file() && bundle_zip_path.is_file() {
        let manifest_text = std::fs::read_to_string(&manifest_path)
            .expect("Failed to read src-tauri/py-runtime/manifest.json");
        let expected_sha = extract_manifest_sha256(&manifest_text).unwrap_or_else(|| {
            panic!(
                "src-tauri/py-runtime/manifest.json missing valid 64-hex `bundle_sha256`"
            )
        });
        let actual_sha = sha256_file_hex(&bundle_zip_path)
            .expect("Failed to compute SHA-256 of src-tauri/py-runtime/runtime-bundle.zip");
        if actual_sha != expected_sha {
            panic!(
                "Bundled Python runtime integrity mismatch at build time: manifest bundle_sha256={expected_sha} != actual={actual_sha}. Re-run `python scripts/prepare_python_runtime.py`."
            );
        }
        println!("cargo:rustc-env=JARVIS_BUNDLED_PY_RUNTIME_SHA256={actual_sha}");
    }

    tauri_build::build()
}

fn extract_manifest_sha256(manifest_json: &str) -> Option<String> {
    let key_idx = manifest_json.find("\"bundle_sha256\"")?;
    let after_key = &manifest_json[key_idx + "\"bundle_sha256\"".len()..];
    let colon_idx = after_key.find(':')?;
    let after_colon = after_key[colon_idx + 1..].trim_start();
    let rest = after_colon.strip_prefix('"')?;
    let end_quote = rest.find('"')?;
    let candidate = rest[..end_quote].trim().to_ascii_lowercase();
    if candidate.len() == 64 && candidate.bytes().all(|b| b.is_ascii_hexdigit()) {
        Some(candidate)
    } else {
        None
    }
}

fn sha256_file_hex(path: &std::path::Path) -> std::io::Result<String> {
    const K: [u32; 64] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4,
        0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe,
        0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f,
        0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
        0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
        0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
        0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116,
        0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
        0xc67178f2,
    ];

    let mut h: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
        0x5be0cd19,
    ];

    let mut compress = |block: &[u8; 64]| {
        let mut w = [0u32; 64];
        for (i, chunk) in block.as_chunks::<4>().0.iter().enumerate() {
            w[i] = u32::from_be_bytes(*chunk);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut hh] = h;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let temp1 = hh
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(K[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let temp2 = s0.wrapping_add(maj);

            hh = g;
            g = f;
            f = e;
            e = d.wrapping_add(temp1);
            d = c;
            c = b;
            b = a;
            a = temp1.wrapping_add(temp2);
        }
        for (dst, val) in h.iter_mut().zip([a, b, c, d, e, f, g, hh]) {
            *dst = dst.wrapping_add(val);
        }
    };

    let mut reader = BufReader::with_capacity(64 * 1024, File::open(path)?);
    let mut total_bits: u64 = 0;
    let mut buf = [0u8; 64 * 1024];
    let mut rem = [0u8; 64];
    let mut rem_len = 0usize;

    loop {
        let n = reader.read(&mut buf)?;
        if n == 0 {
            break;
        }
        total_bits = total_bits.wrapping_add((n as u64) * 8);
        let mut slice = &buf[..n];
        if rem_len > 0 {
            let need = 64 - rem_len;
            if slice.len() >= need {
                rem[rem_len..].copy_from_slice(&slice[..need]);
                compress(&rem);
                rem_len = 0;
                slice = &slice[need..];
            } else {
                rem[rem_len..rem_len + slice.len()].copy_from_slice(slice);
                rem_len += slice.len();
                continue;
            }
        }
        while slice.len() >= 64 {
            let block: &[u8; 64] = slice[..64].try_into().expect("64-byte slice");
            compress(block);
            slice = &slice[64..];
        }
        if !slice.is_empty() {
            rem[..slice.len()].copy_from_slice(slice);
            rem_len = slice.len();
        }
    }

    rem[rem_len] = 0x80;
    rem_len += 1;
    if rem_len > 56 {
        rem[rem_len..].fill(0);
        compress(&rem);
        rem.fill(0);
    } else {
        rem[rem_len..56].fill(0);
    }
    rem[56..].copy_from_slice(&total_bits.to_be_bytes());
    compress(&rem);

    let mut out = String::with_capacity(64);
    for word in h {
        use std::fmt::Write;
        let _ = write!(&mut out, "{word:08x}");
    }
    Ok(out)
}

