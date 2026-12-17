//  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
//  SPDX-License-Identifier: Apache-2.0
//
// The task header of the AGNTCY agentbridge, as the Rust code writes and reads it, so a test can run our layer against
// it. The functions below are copied without change from a2aproject/agentbridge (Apache-2.0, AGNTCY and A2A
// Contributors), commit f064e8df01d3a816d59b2a9d4f5ca5e760540c8f, and a2aproject/polis commit
// 97f24d51e0d50def1b273817186f921b4cee5274:
//
//   PatternKind          crates/agentbridge_mas/src/types.rs
//   render_task_message  crates/agentbridge_mas/src/experiments/mod.rs
//   receive_body         the split of crates/agentbridge_cli/src/commands/register.rs ("Extract the body ...")
//   owner_body           the split of crates/agentbridge/src/owner_intake.rs (admit)
//   wrap_vp, split_vp    crates/polis_identity/src/vp_layer.rs (VP_MAX_BYTES is 8192 in crates/polis_did/src/lib.rs)
//
// Only the types around them are stubs (TaskEnvelope, Epoch, IdentityError). Build and run:
//   rustc --edition 2021 -O agentbridge_task.rs -o agentbridge_task
//   agentbridge_task render <Variant> <task_id hex> <epoch> <body hex>     prints the text as hex
//   agentbridge_task wrap <token hex> <payload hex>                        prints the VP-framed bytes as hex
//   agentbridge_task receive <text hex>                                    prints the body the listener hands its
//                                                                          harness as hex, or ERR
// Strings are hex so that no quoting can change them.

use std::fmt::Write;

#[derive(Copy, Clone, Debug, PartialEq, Eq)]
pub enum PatternKind {
    Preference,
    Cascade,
    Resource,
    Development,
    Unmapped,
}

pub struct Epoch(pub u64);

pub struct TaskEnvelope {
    pub task_id: String,
    pub pattern: PatternKind,
    pub epoch: Epoch,
    pub body: Vec<u8>,
}

#[derive(Debug)]
pub struct IdentityError(String);

const VP_MAX_BYTES: usize = 8192;

fn render_task_message(task: &TaskEnvelope) -> String {
    format!(
        "task_id: {}\npattern: {:?}\nepoch: {}\nbody:\n{}",
        task.task_id,
        task.pattern,
        task.epoch.0,
        String::from_utf8(task.body.clone())
            .unwrap_or_else(|_| String::from_utf8_lossy(&task.body).into_owned())
    )
}

fn receive_body(raw: &str) -> String {
    raw.split_once("\nbody:\n")
        .map(|(_, body)| body)
        .unwrap_or(raw)
        .to_string()
}

#[allow(dead_code)]
fn owner_body(text: &str) -> &str {
    text.split_once("\nbody:\n").map_or(text, |(_, body)| body)
}

const MAGIC: &[u8] = b"POLIS-VP/1";
const FIELD: &[u8] = b"vp_token: ";

fn err(msg: &str) -> IdentityError {
    IdentityError(msg.to_string())
}

pub fn looks_like_vp(bytes: &[u8]) -> bool {
    bytes.starts_with(MAGIC) && bytes.get(MAGIC.len()) == Some(&b'\n')
}

pub fn wrap_vp(vp_token: &str, payload: &[u8]) -> Result<Vec<u8>, IdentityError> {
    if vp_token.is_empty() {
        return Err(err("vp_token cannot be empty"));
    }
    if vp_token.contains('\n') {
        return Err(err("vp_token cannot contain a newline"));
    }
    let layer_len = MAGIC.len() + 1 + FIELD.len() + vp_token.len() + 2;
    if layer_len > VP_MAX_BYTES {
        return Err(IdentityError(format!("VP layer exceeds {VP_MAX_BYTES} bytes")));
    }
    let mut out = Vec::with_capacity(layer_len + payload.len());
    out.extend_from_slice(MAGIC);
    out.push(b'\n');
    out.extend_from_slice(FIELD);
    out.extend_from_slice(vp_token.as_bytes());
    out.extend_from_slice(b"\n\n");
    out.extend_from_slice(payload);
    Ok(out)
}

pub fn split_vp(bytes: &[u8]) -> Result<(Option<&str>, &[u8]), IdentityError> {
    if !looks_like_vp(bytes) {
        return Ok((None, bytes));
    }
    let start = MAGIC.len() + 1;
    let window = &bytes[start..bytes.len().min(VP_MAX_BYTES + 1)];
    let line = window
        .strip_prefix(FIELD)
        .ok_or_else(|| err("VP layer is missing its vp_token"))?;
    let Some(len) = line.iter().position(|b| *b == b'\n') else {
        return Err(if bytes.len() > VP_MAX_BYTES {
            IdentityError(format!("VP layer exceeds {VP_MAX_BYTES} bytes"))
        } else {
            err("VP layer is truncated")
        });
    };
    let end = start + FIELD.len() + len + 2;
    if end > VP_MAX_BYTES {
        return Err(IdentityError(format!("VP layer exceeds {VP_MAX_BYTES} bytes")));
    }
    match bytes.get(end - 1) {
        Some(b'\n') => {}
        Some(_) => return Err(err("VP layer is missing its blank line")),
        None => return Err(err("VP layer is truncated")),
    }
    let token = std::str::from_utf8(&line[..len]).map_err(|_| err("vp_token is not UTF-8"))?;
    if token.is_empty() {
        return Err(err("vp_token cannot be empty"));
    }
    Ok((Some(token), &bytes[end..]))
}

fn unhex(s: &str) -> Vec<u8> {
    (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap()).collect()
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().fold(String::new(), |mut out, b| {
        let _ = write!(out, "{b:02x}");
        out
    })
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("render") => {
            let pattern = match args[1].as_str() {
                "Preference" => PatternKind::Preference,
                "Cascade" => PatternKind::Cascade,
                "Resource" => PatternKind::Resource,
                "Development" => PatternKind::Development,
                "Unmapped" => PatternKind::Unmapped,
                other => panic!("unknown pattern {other}"),
            };
            let task = TaskEnvelope {
                task_id: String::from_utf8(unhex(&args[2])).unwrap(),
                pattern,
                epoch: Epoch(args[3].parse().unwrap()),
                body: unhex(&args[4]),
            };
            println!("{}", hex(render_task_message(&task).as_bytes()));
        }
        Some("wrap") => {
            let token = String::from_utf8(unhex(&args[1])).unwrap();
            match wrap_vp(&token, &unhex(&args[2])) {
                Ok(out) => println!("{}", hex(&out)),
                Err(_) => println!("ERR"),
            }
        }
        Some("receive") => {
            // admit_credential: the VP layer is split off first, then the body is cut out of what is left
            let payload = unhex(&args[1]);
            match split_vp(&payload) {
                Ok((_, rest)) => {
                    let text = String::from_utf8_lossy(rest).into_owned();
                    println!("{}", hex(receive_body(&text).as_bytes()));
                }
                Err(_) => println!("ERR"),
            }
        }
        _ => panic!("render, wrap or receive"),
    }
}
