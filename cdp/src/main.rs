//! the `human-cdp` proxy: listens for automation clients and relays them to one browser, with
//! their input played by one hand.

use human_cdp::{Cdp, HEURISTIC, Hand, Output, Pipe, X11};
use std::fs::File;
use std::net::TcpListener;
use std::os::fd::{FromRawFd, RawFd};
use std::path::Path;
use std::process::ExitCode;
use std::sync::{Arc, Mutex};
use std::thread;

const USAGE: &str = "usage: human-cdp [--listen host:port] [--upstream host:port | --pipe read_fd,write_fd] [--model path|heuristic] [--seed n] [--output cdp|x11] [--display :n]";
const VERSION: &str = env!("CARGO_PKG_VERSION");
const LISTEN: &str = "127.0.0.1:9223";
const UPSTREAM: &str = "127.0.0.1:9222";
const TRAINED: &str = "data/trained.json";
const SEED: u64 = 7;
const CDP: &str = "cdp";
const X11_OUTPUT: &str = "x11";

struct Options {
    listen: String,
    upstream: String,
    model: String,
    seed: u64,
    output: String,
    display: String,
    pipe: Option<(RawFd, RawFd)>,
}

/// reads a pipe given as the fds this process inherited to read the browser from and write it to.
fn pipe_fds(value: &str) -> Result<(RawFd, RawFd), String> {
    let (read, write) = value.split_once(',').ok_or(USAGE)?;
    let fd = |text: &str| text.trim().parse::<RawFd>().map_err(|_| USAGE.to_string());
    Ok((fd(read)?, fd(write)?))
}

/// opens the browser's pipe from the fds this process was handed for it.
fn open_pipe((read, write): (RawFd, RawFd)) -> Arc<Pipe> {
    // SAFETY: the parent hands these fds to this process for the pipe alone, and nothing else
    // here opens or closes them
    let (reader, writer) = unsafe { (File::from_raw_fd(read), File::from_raw_fd(write)) };
    Pipe::new(reader, writer)
}

/// reads the options. the model is the trained one if there is one, as autoplay chooses, and the
/// display is the one this process was started on.
fn options() -> Result<Options, String> {
    let trained = Path::new(TRAINED).exists();
    let model = [HEURISTIC, TRAINED][usize::from(trained)];
    let mut options = Options {
        listen: LISTEN.into(),
        upstream: UPSTREAM.into(),
        model: model.into(),
        seed: SEED,
        output: CDP.into(),
        display: std::env::var("DISPLAY").unwrap_or_default(),
        pipe: None,
    };
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    for pair in arguments.chunks(2) {
        let [name, value] = pair else {
            return Err(USAGE.into());
        };
        match name.as_str() {
            "--listen" => options.listen.clone_from(value),
            "--upstream" => options.upstream.clone_from(value),
            "--model" => options.model.clone_from(value),
            "--seed" => options.seed = value.parse().map_err(|_| USAGE.to_string())?,
            "--output" => options.output.clone_from(value),
            "--display" => options.display.clone_from(value),
            "--pipe" => options.pipe = Some(pipe_fds(value)?),
            _ => return Err(USAGE.into()),
        }
    }
    Ok(options)
}

fn output(options: &Options) -> Result<Box<dyn Output>, String> {
    match options.output.as_str() {
        CDP => Ok(Box::new(Cdp::default())),
        X11_OUTPUT => Ok(Box::new(X11::connect(&options.display)?)),
        _ => Err(USAGE.into()),
    }
}

/// loads the model and output and starts the one hand, or says why it could not.
fn start(options: &Options) -> Result<(Hand, TcpListener), String> {
    let model = human_cdp::load(&options.model, options.seed)?;
    let hand = Hand::start(Arc::new(Mutex::new(model)), output(options)?);
    let listener = TcpListener::bind(&options.listen)
        .map_err(|error| format!("{}: {error}", options.listen))?;
    Ok((hand, listener))
}

fn main() -> ExitCode {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    if matches!(arguments.as_slice(), [flag] if flag == "--version" || flag == "-V") {
        println!("human-cdp {VERSION}");
        return ExitCode::SUCCESS;
    }
    let options = match options() {
        Ok(options) => options,
        Err(error) => {
            eprintln!("{error}");
            return ExitCode::from(2);
        }
    };
    let (hand, listener) = match start(&options) {
        Ok(started) => started,
        Err(error) => {
            eprintln!("human-cdp: {error}");
            return ExitCode::FAILURE;
        }
    };
    let pipe = options.pipe.map(open_pipe);
    let (listen, upstream) = (options.listen, options.upstream);
    let browser = if pipe.is_some() { "a pipe" } else { &upstream };
    eprintln!(
        "human-cdp: {listen} relays {browser} with {} through {}",
        options.model, options.output
    );
    for client in listener.incoming().flatten() {
        let (hand, upstream, own) = (hand.clone(), upstream.clone(), listen.clone());
        let pipe = pipe.clone();
        thread::spawn(move || {
            let served = match &pipe {
                Some(pipe) => human_cdp::serve_pipe(client, pipe, &own, &hand),
                None => human_cdp::serve(client, &upstream, &own, &hand),
            };
            if let Err(error) = served {
                eprintln!("human-cdp: {error}");
            }
        });
    }
    ExitCode::SUCCESS
}
