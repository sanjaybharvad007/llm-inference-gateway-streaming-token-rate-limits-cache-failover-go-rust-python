//! bpetok train corpus.txt -n 500 -o merges.txt
//! bpetok encode merges.txt "some text"        prints the token ids
//! bpetok count  merges.txt < file             prints the number of tokens on standard input
use bpetok::Tokenizer;
use std::io::Read;
use std::process::ExitCode;

fn run(args: &[String]) -> Result<String, String> {
    let load = |path: &str| std::fs::read_to_string(path).map_err(|e| format!("cannot read {path}: {e}")).and_then(|t| Tokenizer::from_text(&t));
    match args {
        [cmd, corpus, n_flag, n, o_flag, out] if cmd == "train" && n_flag == "-n" && o_flag == "-o" => {
            let count: usize = n.parse().map_err(|_| "-n needs a whole number".to_string())?;
            let data = std::fs::read(corpus).map_err(|e| format!("cannot read {corpus}: {e}"))?;
            let t = Tokenizer::train(&data, count);
            std::fs::write(out, t.to_text()).map_err(|e| format!("cannot write {out}: {e}"))?;
            Ok(format!("{} merges, vocabulary {}", t.merges.len(), t.vocab_size()))
        }
        [cmd, merges, text] if cmd == "encode" => Ok(load(merges)?.encode(text.as_bytes()).iter().map(u32::to_string).collect::<Vec<_>>().join(" ")),
        [cmd, merges] if cmd == "count" => {
            let mut data = Vec::new();
            std::io::stdin().read_to_end(&mut data).map_err(|e| e.to_string())?;
            Ok(load(merges)?.count(&data).to_string())
        }
        _ => Err("usage: bpetok train CORPUS -n MERGES -o FILE | bpetok encode FILE TEXT | bpetok count FILE < TEXT".into()),
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match run(&args) {
        Ok(text) => {
            println!("{text}");
            ExitCode::SUCCESS
        }
        Err(message) => {
            eprintln!("bpetok: {message}");
            ExitCode::from(2)
        }
    }
}
