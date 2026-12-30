use std::fs;
use std::path::Path;

use volute::{elab, modules};

#[test]
fn every_file_that_the_tour_links_exists() {
    let tour = fs::read_to_string("TOUR.md").unwrap();
    let links = tour.split("](").skip(1);
    let targets = links.map(|rest| rest.split(')').next().unwrap());
    let missing: Vec<&str> = targets
        .filter(|target| !target.starts_with("https://") && !Path::new(target).exists())
        .collect();
    assert!(missing.is_empty(), "TOUR.md links {missing:?}");
}

#[test]
fn every_program_in_the_tour_is_elaborated() {
    let tour = fs::read_to_string("TOUR.md").unwrap();
    for rest in tour.split("```volute").skip(1) {
        let program = rest.split("```").next().unwrap().to_string() + "main () i32 := 0;";
        let sources = modules::read(Path::new("main.volute"), &program).unwrap();
        elab::elaborate(&sources).unwrap();
    }
}
