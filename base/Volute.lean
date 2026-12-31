/-
What the kernel is told about the compiler's primitives, where Lean's own library does not say it already.
No proof here is made by a tactic: the lemmas that tactics cite would come into the export with it.
`noncomputable`: Lean is asked to check these definitions, not to compile them.
-/
noncomputable section
namespace Volute

universe u

/-!
A function that calls itself is behind a lock, or the kernel would run it wherever it met it. Every definition and every
theorem of a program is about any key, and knows of none that it is the one that turns.
-/

structure Key : Type where
  turns : Bool
  does : true = turns

def Key.master : Key := ⟨true, Eq.refl true⟩

/-- `it`, for whoever has the key that turns. The kernel cannot look into it with any other. -/
def locked {R : Sort u} (key : Key) (it : R) : R := @Eq.rec Bool true (fun _ _ => R) it key.turns key.does

theorem with_any (P : Key → Prop) (h : P Key.master) (key : Key) : P key :=
  @Key.rec P (fun turns does => @Eq.rec Bool true (fun t d => P ⟨t, d⟩) h turns does) key

/-- Two values that are the same with the key that turns are the same with any. -/
theorem by_opening {T : Key → Type} (a b : (key : Key) → T key) (h : a Key.master = b Key.master) (key : Key) :
    a key = b key :=
  with_any (fun key => a key = b key) h key

/-- What is so of a value is so of it behind a lock. -/
theorem unlocked {R : Sort u} (key : Key) (it : R) (P : R → Prop) (h : P it) : P (locked key it) :=
  with_any (fun key => P (locked key it)) h key

/-! `if`, `and` and `or`: each side of a test is a function of the fact that the test came out its way. -/

def ite {R : Sort u} (test : Bool) (yes : test = true → R) (no : test = false → R) : R :=
  @Bool.rec (fun b => test = b → R) no yes test (Eq.refl test)

def bool.eq (a b : Bool) : Bool := @Bool.rec (fun _ => Bool) (Bool.not b) b a

/-!
Every step of a proof that `src/prove.rs` finds is one of these theorems or one about an operator below, applied to lines before
it. Or it opens a lock: `by_opening`, or what `src/lean.rs` proves of a function for a case. Each says that two values are the
same, and its arguments say which two. So the kernel only has to compute where one is said to evaluate to the other: for
`by_evaluation`, `by_opening`, and for what `as_evaluated` is given.
-/

theorem by_evaluation (T : Type) (a : T) : a = a := Eq.refl a
theorem as_evaluated (T : Type) (a b : T) (h : a = b) : a = b := h
theorem turned (T : Type) (a b : T) (h : a = b) : b = a := h.symm
theorem then_same (T : Type) (a b c : T) (h : a = b) (k : b = c) : a = c := h.trans k
theorem with_same (T R : Type) (f : T → R) (a b : T) (c : R) (h : a = b) (k : f b = c) : f a = c := (congrArg f h).trans k

theorem ite_true (R : Type) (a : Bool) (yes : a = true → R) (no : a = false → R) (h : a = true) : ite a yes no = yes h :=
  @Bool.rec (fun x => (yes : x = true → R) → (no : x = false → R) → (h : x = true) → ite x yes no = yes h)
    (fun _ _ h => Bool.noConfusion h) (fun yes _ h => Eq.refl (yes h)) a yes no h

theorem ite_false (R : Type) (a : Bool) (yes : a = true → R) (no : a = false → R) (h : a = false) : ite a yes no = no h :=
  @Bool.rec (fun x => (yes : x = true → R) → (no : x = false → R) → (h : x = false) → ite x yes no = no h)
    (fun _ no h => Eq.refl (no h)) (fun _ _ h => Bool.noConfusion h) a yes no h

/-- Two proofs of one fact are the same, so the arms on the right are those on the left. -/
theorem ite_same (R : Type) (a b : Bool) (yes : a = true → R) (no : a = false → R) (h : a = b) :
    ite a yes no = ite b (fun k => yes (h.trans k)) (fun k => no (h.trans k)) :=
  @Eq.rec Bool a (fun x e => ite a yes no = ite x (fun k => yes (e.trans k)) (fun k => no (e.trans k))) (Eq.refl _) b h

theorem either (R : Type) (a : Bool) (yes no : R) (h : no = yes) : ite a (fun _ => yes) (fun _ => no) = yes :=
  @Bool.rec (fun x => ite x (fun _ => yes) (fun _ => no) = yes) h (Eq.refl yes) a

theorem and_left (a : Bool) (b : a = true → Bool) (h : ite a b (fun _ => false) = true) : a = true :=
  @Bool.rec (fun x => (b : x = true → Bool) → ite x b (fun _ => false) = true → x = true)
    (fun _ h => h) (fun _ _ => Eq.refl true) a b h

theorem or_left (a : Bool) (b : a = false → Bool) (h : ite a (fun _ => true) b = false) : a = false :=
  @Bool.rec (fun x => (b : x = false → Bool) → ite x (fun _ => true) b = false → x = false)
    (fun _ _ => Eq.refl false) (fun _ h => h) a b h

theorem of_not (a b : Bool) (h : Bool.not a = b) : a = Bool.not b :=
  (@Bool.rec (fun x => x = Bool.not (Bool.not x)) (Eq.refl false) (Eq.refl true) a).trans (congrArg Bool.not h)

/-- Where what is known cannot all be so, anything is. -/
theorem of_never (T : Type) (a b : T) (h : true = false) : a = b := Bool.noConfusion h

/-! `==` on `bool`, and below on `i32`, says that the two are the same, and of two that are the same it says so. -/

theorem bool.eq_of_same (a b : Bool) (h : a = b) : bool.eq a b = true :=
  (congrArg (bool.eq a) h.symm).trans (@Bool.rec (fun x => bool.eq x x = true) (Eq.refl true) (Eq.refl true) a)
theorem bool.same_of_eq (a b : Bool) (h : bool.eq a b = true) : a = b :=
  @Bool.rec (fun x => bool.eq x b = true → x = b) (fun h => (of_not b true h).symm) (fun h => h.symm) a h
theorem bool.eq_turned (a b : Bool) : bool.eq a b = bool.eq b a :=
  @Bool.rec (fun x => bool.eq x b = bool.eq b x)
    (@Bool.rec (fun y => bool.eq false y = bool.eq y false) (Eq.refl true) (Eq.refl false) b)
    (@Bool.rec (fun y => bool.eq true y = bool.eq y true) (Eq.refl false) (Eq.refl true) b) a

/-! Comparisons are of `Nat`s, so this serves every type of integers. -/

theorem lt_of_not_le (a b : Nat) (h : Nat.ble b a = false) : Nat.blt a b = true :=
  Nat.ble_eq_true_of_le (Nat.lt_of_not_le fun r => Bool.noConfusion ((Nat.ble_eq_true_of_le r).symm.trans h))

theorem not_lt_of_le (a b : Nat) (h : Nat.ble b a = true) : Nat.blt a b = false :=
  Bool.eq_false_of_ne_true fun r => Nat.not_lt_of_le (Nat.le_of_ble_eq_true h) (Nat.le_of_ble_eq_true r)

theorem lt_is_not (a b : Nat) : Nat.blt a b = Bool.not (Nat.ble b a) :=
  @Bool.rec (fun x => Nat.ble b a = x → Nat.blt a b = Bool.not x) (lt_of_not_le a b) (not_lt_of_le a b) (Nat.ble b a) (Eq.refl _)

/-!
Arithmetic, comparisons, bits and shifts are over `Nat`, whose operations the kernel computes itself on numbers.
Lean's own (`Int32.land`) carry proofs that would triple the base. `wrap` keeps the low bits, so none of these needs
a proof.

The kernel counts by ones when an operation meets a number and something it does not know, or when it lays an operation
on two numbers beside another term. It may do either while it finds that two terms differ, so no operator here gives it
the chance. `both` hands an operation its operands together, once both are numbers, and what the operation gives is
taken apart at once (`wrap`, `whether`), which makes the kernel compute it.
-/

namespace i32
def bits (a : Int32) : Nat := a.toBitVec.toNat
/-- The value of these bits plus 2147483648, so that the order of keys is the order of signed values. -/
def key (x : Nat) : Nat := Nat.mod (Nat.add 2147483648 x) 4294967296
/-- `k` of `n` once `n` is a number, and stuck until then. The cases do not have `k` in them, or the kernel would lay
those of two that are stuck beside each other, and `k 0` alone, or `k (m + 1)` alone, is enough to make it count. -/
def known {R : Type} (n : Nat) (k : Nat → R) : R :=
  @Nat.rec (fun _ => (Nat → R) → R) (fun k => k 0) (fun m _ k => k (Nat.succ m)) n k
def both {R : Type} (a b : Int32) (k : Nat → Nat → R) : R :=
  known (bits a) (fun x => known (bits b) fun y (k : Nat → Nat → R) => k x y) k
def wrap (n : Nat) : Int32 := known (Nat.mod n 4294967296) Int32.ofNat
def whether (test : Bool) : Bool := @Bool.rec (fun _ => Bool) false true test
def add (a b : Int32) : Int32 := both a b fun x y => wrap (Nat.add x y)
def sub (a b : Int32) : Int32 := both a b fun x y => wrap (Nat.sub (Nat.add 4294967296 x) y)
def mul (a b : Int32) : Int32 := both a b fun x y => wrap (Nat.mul x y)
/-- Lean's own division, of operands that are numbers. -/
def quo (a b : Int32) : Int32 := both a b fun x y => wrap (bits (Int32.div (Int32.ofNat x) (Int32.ofNat y)))
def rem (a b : Int32) : Int32 := both a b fun x y => wrap (bits (Int32.mod (Int32.ofNat x) (Int32.ofNat y)))
def neg (a : Int32) : Int32 := known (bits a) fun x => wrap (Nat.sub 4294967296 x)
def lt (a b : Int32) : Bool := both a b fun x y => whether (Nat.blt (key x) (key y))
def le (a b : Int32) : Bool := both a b fun x y => whether (Nat.ble (key x) (key y))
def eq (a b : Int32) : Bool := both a b fun x y => whether (Nat.beq x y)
def and (a b : Int32) : Int32 := both a b fun x y => wrap (Nat.land x y)
def or (a b : Int32) : Int32 := both a b fun x y => wrap (Nat.lor x y)
def xor (a b : Int32) : Int32 := both a b fun x y => wrap (Nat.xor x y)
def not (a : Int32) : Int32 := known (bits a) fun x => wrap (Nat.sub 4294967295 x)
def shl (a b : Int32) : Int32 := both a b fun x y => wrap (Nat.shiftLeft x (Nat.mod y 32))
/-- The shift that keeps the sign: a negative number's bits are first given 32 ones above them, which shift in. -/
def shr (a b : Int32) : Int32 := both a b fun x y =>
  wrap (Nat.shiftRight (Nat.add x (Nat.mul 18446744069414584320 (Nat.shiftRight x 31))) (Nat.mod y 32))

theorem known_is {R : Type} (n : Nat) (k : Nat → R) : known n k = k n :=
  @Nat.rec (fun n => known n k = k n) (Eq.refl (k 0)) (fun m _ => Eq.refl (k (Nat.succ m))) n
theorem both_is {R : Type} (a b : Int32) (k : Nat → Nat → R) : both a b k = k (bits a) (bits b) :=
  (congrFun (known_is (bits a) fun x => known (bits b) fun y (k : Nat → Nat → R) => k x y) k).trans
    (congrFun (known_is (bits b) fun y (k : Nat → Nat → R) => k (bits a) y) k)
theorem whether_is (test : Bool) : whether test = test :=
  @Bool.rec (fun test => whether test = test) (Eq.refl false) (Eq.refl true) test
theorem lt_is (a b : Int32) : lt a b = Nat.blt (key (bits a)) (key (bits b)) :=
  (both_is a b fun x y => whether (Nat.blt (key x) (key y))).trans (whether_is _)
theorem le_is (a b : Int32) : le a b = Nat.ble (key (bits a)) (key (bits b)) :=
  (both_is a b fun x y => whether (Nat.ble (key x) (key y))).trans (whether_is _)

theorem lt_is_not (a b : Int32) : lt a b = Bool.not (le b a) :=
  (lt_is a b).trans ((Volute.lt_is_not (key (bits a)) (key (bits b))).trans (congrArg Bool.not (le_is b a).symm))

theorem eq_is (a b : Int32) : eq a b = Nat.beq (bits a) (bits b) :=
  (both_is a b fun x y => whether (Nat.beq x y)).trans (whether_is _)
theorem bits_lt (a : Int32) : bits a < 4294967296 := a.toUInt32.toBitVec.toFin.isLt
theorem of_bits (a : Int32) : Int32.ofNat (bits a) = a :=
  congrArg (fun f : Fin (2 ^ 32) => Int32.ofUInt32 (UInt32.ofBitVec (BitVec.ofFin f)))
    (Fin.eq_of_val_eq (Nat.mod_eq_of_lt (bits_lt a)))
theorem same_of_bits (a b : Int32) (h : bits a = bits b) : a = b :=
  (of_bits a).symm.trans ((congrArg Int32.ofNat h).trans (of_bits b))
theorem same_of_eq (a b : Int32) (h : eq a b = true) : a = b :=
  same_of_bits a b (Nat.eq_of_beq_eq_true ((eq_is a b).symm.trans h))
theorem eq_of_same (a b : Int32) (h : a = b) : eq a b = true :=
  (congrArg (eq a) h.symm).trans ((eq_is a a).trans (Nat.beq_refl (bits a)))
theorem eq_turned (a b : Int32) : eq a b = eq b a :=
  @Bool.rec (fun x => eq a b = x → x = eq b a)
    (fun h => (Bool.eq_false_of_ne_true fun k => Bool.noConfusion (h.symm.trans (eq_of_same a b (same_of_eq b a k).symm))).symm)
    (fun h => (eq_of_same b a (same_of_eq a b h).symm).symm) (eq a b) (Eq.refl _)
theorem lt_of_same (a b : Int32) (h : a = b) : lt a b = false :=
  (congrArg (lt a) h.symm).trans ((lt_is a a).trans (not_lt_of_le _ _ (Nat.ble_eq_true_of_le (Nat.le_refl (key (bits a))))))

/-! The laws of `i32` that a program's lemmas start from, in `library/laws.volute`. -/

theorem le_of_lt (a b : Int32) (h : lt a b = true) : le a b = true :=
  (le_is a b).trans (Nat.ble_eq_true_of_le (Nat.le_of_lt (Nat.le_of_ble_eq_true ((lt_is a b).symm.trans h))))
theorem le_trans (a b c : Int32) (h : le a b = true) (k : le b c = true) : le a c = true :=
  (le_is a c).trans (Nat.ble_eq_true_of_le (Nat.le_trans
    (Nat.le_of_ble_eq_true ((le_is a b).symm.trans h)) (Nat.le_of_ble_eq_true ((le_is b c).symm.trans k))))
/-- `key` turns itself around: twice 2147483648 is a whole turn. -/
theorem key_key (a : Int32) : key (key (bits a)) = bits a :=
  (Nat.add_mod_mod 2147483648 (Nat.add 2147483648 (bits a)) 4294967296).trans
    ((congrArg (fun n => Nat.mod n 4294967296) (Nat.add_assoc 2147483648 2147483648 (bits a)).symm).trans
      ((Nat.add_mod_left 4294967296 (bits a)).trans (Nat.mod_eq_of_lt (bits_lt a))))
theorem same_of_le (a b : Int32) (h : le a b = true) (k : le b a = true) : a = b :=
  same_of_bits a b ((key_key a).symm.trans ((congrArg key (Nat.le_antisymm
    (Nat.le_of_ble_eq_true ((le_is a b).symm.trans h)) (Nat.le_of_ble_eq_true ((le_is b a).symm.trans k)))).trans (key_key b)))

theorem add_is (a b : Int32) : add a b = Int32.ofNat (Nat.mod (Nat.add (bits a) (bits b)) 4294967296) :=
  (both_is a b fun x y => wrap (Nat.add x y)).trans (known_is _ Int32.ofNat)
theorem zero_add (a : Int32) : add (Int32.ofNat 0) a = a :=
  (add_is (Int32.ofNat 0) a).trans
    ((congrArg Int32.ofNat ((congrArg (fun n => Nat.mod n 4294967296) (Nat.zero_add (bits a))).trans (Nat.mod_eq_of_lt (bits_lt a)))).trans (of_bits a))
theorem add_comm (a b : Int32) : add a b = add b a :=
  (add_is a b).trans ((congrArg (fun n => Int32.ofNat (Nat.mod n 4294967296)) (Nat.add_comm (bits a) (bits b))).trans (add_is b a).symm)
theorem add_add_is (a b c : Int32) :
    add (add a b) c = Int32.ofNat (Nat.mod (Nat.add (Nat.add (bits a) (bits b)) (bits c)) 4294967296) :=
  (add_is (add a b) c).trans (congrArg Int32.ofNat
    ((congrArg (fun v => Nat.mod (Nat.add (bits v) (bits c)) 4294967296) (add_is a b)).trans
      ((Nat.mod_add_mod (Nat.mod (Nat.add (bits a) (bits b)) 4294967296) 4294967296 (bits c)).trans
        (Nat.mod_add_mod (Nat.add (bits a) (bits b)) 4294967296 (bits c)))))
theorem add_assoc (a b c : Int32) : add (add a b) c = add a (add b c) :=
  (add_add_is a b c).trans ((congrArg (fun n => Int32.ofNat (Nat.mod n 4294967296))
    ((Nat.add_assoc (bits a) (bits b) (bits c)).trans (Nat.add_comm (bits a) (Nat.add (bits b) (bits c))))).trans
      ((add_add_is b c a).symm.trans (add_comm (add b c) a)))
end i32

/-! A span is a length and a function from the indices below it, and a text is the span of its bytes. -/

def u64.lt (a b : UInt64) : Bool := Nat.blt a.toNat b.toNat

structure Span (T : Type u) : Type u where
  len : UInt64
  get : (i : UInt64) → u64.lt i len = true → T

/-- Bytes held as one number, the first byte lowest: how a text reaches the kernel. -/
def Span.bytes (len : UInt64) (digits : Nat) : Span UInt8 :=
  ⟨len, fun i _ => UInt8.ofNat (Nat.shiftRight digits (Nat.mul 8 i.toNat))⟩

structure Text : Type where
  utf8 : Span UInt8

/-! A run of a program, which gives an `R` if it ends. It has no fields: one value, which says nothing of `R`'s. -/

structure Run (R : Type) : Type

/-- The run that ends at once with this value. -/
def Run.done {R : Type} (_ : R) : Run R := Run.mk

/-- The first run, then the rest, which is a function of what the first gave. -/
def Run.bind {A R : Type} (_ : Run A) (_ : A → Run R) : Run R := Run.mk

/-- What `main` is handed. Opaque, so that nothing but `main` has one to hand on. -/
opaque IO : Type := Unit

/-! A box is what it holds: who else holds it is the running program's business, and no proof can tell. -/

def arc.new (T : Type) (value : T) : T := value
def arc.get (T : Type) (box : T) : T := box

end Volute
