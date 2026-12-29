use volute::kernel;

const IDENTITY: &str = include_str!("identity.ndjson");

#[test]
fn accepts_a_proof_that_p_implies_p() {
    kernel::check(IDENTITY).unwrap();
}

#[test]
#[should_panic(expected = "self.def_eq(u, v)")]
fn refuses_a_value_without_its_type() {
    let proof = r#""lam":{"name":3,"type":1,"body":1,"#;
    let proposition = r#""lam":{"name":3,"type":1,"body":2,"#;
    let tampered = IDENTITY.replace(proof, proposition);
    assert_ne!(tampered, IDENTITY);
    kernel::check(&tampered).unwrap();
}
