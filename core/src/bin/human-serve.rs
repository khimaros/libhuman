//! answers json requests on stdin, one per line, for programs that cannot link the library. a
//! static build of this runs on devices with no usable libc, so they still run the same code.

use human::{Model, reply};
use std::io::{self, BufRead, Write};
use std::path::Path;
use std::process::ExitCode;

const USAGE: &str = "usage: human-serve <model.json> <seed>";
const VERSION: &str = env!("CARGO_PKG_VERSION");

fn serve(mut model: Model) -> io::Result<()> {
    let mut out = io::stdout().lock();
    for line in io::stdin().lock().lines() {
        writeln!(out, "{}", reply(&mut model, &line?))?;
        out.flush()?;
    }
    Ok(())
}

fn main() -> ExitCode {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    if matches!(arguments.as_slice(), [flag] if flag == "--version" || flag == "-V") {
        println!("human-serve {VERSION}");
        return ExitCode::SUCCESS;
    }
    let [path, seed] = arguments.as_slice() else {
        eprintln!("{USAGE}");
        return ExitCode::from(2);
    };
    let Ok(seed) = seed.parse() else {
        eprintln!("{USAGE}");
        return ExitCode::from(2);
    };
    match Model::load(Path::new(path), seed).map(serve) {
        Ok(Ok(())) => ExitCode::SUCCESS,
        Ok(Err(error)) => {
            eprintln!("{error}");
            ExitCode::FAILURE
        }
        Err(error) => {
            eprintln!("{error}");
            ExitCode::FAILURE
        }
    }
}
