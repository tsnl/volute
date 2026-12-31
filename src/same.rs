//! Which values are the same, as far as that follows from what is known when equals are put for equals. This is congruence
//! closure (Nelson and Oppen, "Fast decision procedures based on congruence closure", 1980), and it writes down why, as
//! Nieuwenhuis and Oliveras do ("Proof-producing congruence closure", 2005).

use std::collections::{BTreeMap, BTreeSet};
use std::mem;
use std::rc::Rc;

use crate::core::{Line, Reason};
use crate::eval::BY_EVALUATION;
use crate::value::Value;

//
// Public API
//

/// The lines that are written so far, of which a proof needs only some. The number of a line stands for what is in it.
#[derive(Default)]
pub struct Same {
    pub lines: Vec<Line<Rc<Value>>>,
    /// Each value of the running program that is in a line.
    pub nodes: BTreeMap<usize, Node>,
    /// The places of the variables that are names for a value.
    pub names: BTreeSet<usize>,
}

#[derive(Clone)]
pub struct Node {
    /// The line of its type.
    pub ty: usize,
    /// The value with a hole for each of its parts, which are nodes too. Equal parts have one.
    pub form: Rc<Value>,
    pub parts: BTreeSet<usize>,
    /// The nodes that are known to be the same are a class. The plainest of them speaks for it: this one.
    pub class: usize,
    /// The line that says that the node is that one.
    is_its_class: usize,
    /// The nodes of the class, if this is the one that speaks for it.
    members: Vec<usize>,
}

impl Same {
    pub fn write(&mut self, line: Line<Rc<Value>>) -> usize {
        self.lines.push(line);
        self.lines.len() - 1
    }

    pub fn by(&mut self, reason: impl Into<Reason>, about: &[usize]) -> usize {
        self.write(Line::By(reason.into(), about.to_vec()))
    }

    pub fn value(&self, line: usize) -> Value {
        match &self.lines[line] {
            Line::Of(value) => (**value).clone(),
            Line::By(..) => unreachable!("this line is a step"),
        }
    }

    /// What speaks for the class of a node.
    pub fn plain(&self, node: usize) -> Value {
        self.value(self.nodes[&node].class)
    }

    /// Makes a node of a line that is a value.
    pub fn add(&mut self, line: usize, ty: usize, form: Value, parts: BTreeSet<usize>) {
        let node = Node {
            ty,
            form: Rc::new(form),
            parts,
            class: line,
            is_its_class: self.by(BY_EVALUATION, &[ty, line]),
            members: vec![line],
        };
        self.nodes.insert(line, node);
    }

    pub fn are_one(&self, one: usize, other: usize) -> bool {
        self.nodes[&one].class == self.nodes[&other].class
    }

    /// The line that says that two nodes of one class are the same.
    pub fn step(&mut self, one: usize, other: usize) -> usize {
        let Node { ty, class, .. } = self.nodes[&one];
        let [is_class, other_is] = [one, other].map(|it| self.nodes[&it].is_its_class);
        let class_is = self.by("turned", &[ty, other, class, other_is]);
        self.then([one, class, other], [is_class, class_is])
    }

    /// Makes one class of two, where the theorem says of these lines that the one node is the other.
    pub fn join(&mut self, one: usize, other: usize, reason: impl Into<Reason>, about: &[usize]) {
        if self.are_one(one, other) {
            return;
        }
        let (ty, line) = (self.nodes[&one].ty, self.by(reason, about));
        let turned = self.by("turned", &[ty, one, other, line]);
        match self.plainness(one) < self.plainness(other) {
            true => self.move_class(other, one, turned),
            false => self.move_class(one, other, line),
        }
    }

    /// The plainest value of a class is a made one, and then the smallest. A name is less plain than what is bound before it,
    /// since that may be a part of what it stands for.
    fn plainness(&self, node: usize) -> (bool, usize, usize) {
        let value = self.plain(node);
        let place = match value {
            Value::Variable(place, _) if self.names.contains(&place) => place,
            _ => 0,
        };
        (!value.is_made(), value.size(), place)
    }

    /// Each node of the class of the one is what spoke for that, which is the one, which is the other, which is what speaks
    /// for its class.
    fn move_class(&mut self, one: usize, other: usize, one_is_other: usize) {
        let [former, class] = [one, other].map(|it| self.nodes[&it].class);
        let (former_is, other_is) = (self.step(former, one), self.nodes[&other].is_its_class);
        let former_is = self.then([former, one, other], [former_is, one_is_other]);
        let former_is = self.then([former, other, class], [former_is, other_is]);
        let members = mem::take(&mut self.nodes.get_mut(&former).unwrap().members);
        for member in &members {
            let lines = [self.nodes[member].is_its_class, former_is];
            let is_its_class = self.then([*member, former, class], lines);
            let node = self.nodes.get_mut(member).unwrap();
            (node.class, node.is_its_class) = (class, is_its_class);
        }
        let speaker = self.nodes.get_mut(&class).unwrap();
        speaker.members.extend(members);
    }

    /// The first is the second and the second the third, as these lines say, so the first is the third.
    fn then(&mut self, nodes: [usize; 3], [line, next]: [usize; 2]) -> usize {
        match nodes {
            [first, second, _] if first == second => next,
            [_, second, third] if second == third => line,
            [first, second, third] => {
                let ty = self.nodes[&first].ty;
                self.by("then_same", &[ty, first, second, third, line, next])
            }
        }
    }

    /// The lines that this one rests on, by their numbers, and itself as the last.
    pub fn proof(&self, last: usize) -> BTreeMap<usize, Line<Rc<Value>>> {
        let (mut needed, mut lines) = (BTreeSet::from([last]), BTreeMap::new());
        while let Some(line) = needed.pop_last() {
            if let Line::By(_, about) = &self.lines[line] {
                needed.extend(about);
            }
            lines.insert(line, self.lines[line].clone());
        }
        lines
    }
}
