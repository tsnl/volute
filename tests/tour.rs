use std::fs;
use std::path::Path;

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
