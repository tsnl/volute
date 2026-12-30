/-
What the kernel is told about the compiler's primitives, where Lean's own library does not say it already.
No proof here is made by a tactic: the lemmas that tactics cite would come into the export with it.
`noncomputable`: Lean is asked to check these definitions, not to compile them.
-/
noncomputable section
namespace Volute

universe u

/-! `if`, `and` and `or`: each side of a test is a function of the fact that the test came out its way. -/

def ite {R : Sort u} (test : Bool) (yes : test = true → R) (no : test = false → R) : R :=
  @Bool.rec (fun b => test = b → R) no yes test (Eq.refl test)

def bool.eq (a b : Bool) : Bool := @Bool.rec (fun _ => Bool) (Bool.not b) b a

/-!
Every step of a proof that `src/prove.rs` finds is one of these, or of the last four of `i32`, applied. The statement of
each is in its arguments, as the compiler evaluated it, so the kernel only ever compares a statement with what it
evaluates to, and never two that were written apart.
-/

theorem by_evaluation (a : Bool) : a = a := Eq.refl a
theorem as_evaluated (a b : Bool) (h : a = b) : a = b := h

theorem and_left (a : Bool) (b : a = true → Bool) (h : ite a b (fun _ => false) = true) : a = true :=
  @Bool.rec (fun x => (b : x = true → Bool) → ite x b (fun _ => false) = true → x = true)
    (fun _ h => h) (fun _ _ => Eq.refl true) a b h

theorem and_right (a : Bool) (b : a = true → Bool) (h : ite a b (fun _ => false) = true) : b (and_left a b h) = true :=
  @Bool.rec (fun x => (b : x = true → Bool) → (h : ite x b (fun _ => false) = true) → b (and_left x b h) = true)
    (fun _ h => Bool.noConfusion (show false = true from h)) (fun _ h => h) a b h

theorem or_left (a : Bool) (b : a = false → Bool) (h : ite a (fun _ => true) b = false) : a = false :=
  @Bool.rec (fun x => (b : x = false → Bool) → ite x (fun _ => true) b = false → x = false)
    (fun _ _ => Eq.refl false) (fun _ h => h) a b h

theorem or_right (a : Bool) (b : a = false → Bool) (h : ite a (fun _ => true) b = false) : b (or_left a b h) = false :=
  @Bool.rec (fun x => (b : x = false → Bool) → (h : ite x (fun _ => true) b = false) → b (or_left x b h) = false)
    (fun _ h => h) (fun _ h => Bool.noConfusion (show true = false from h)) a b h

theorem of_not (a : Bool) (h : Bool.not a = true) : a = false :=
  @Bool.rec (fun x => Bool.not x = true → x = false)
    (fun _ => Eq.refl false) (fun h => Bool.noConfusion (show false = true from h)) a h

theorem of_not_not (a : Bool) (h : Bool.not a = false) : a = true :=
  @Bool.rec (fun x => Bool.not x = false → x = true)
    (fun h => Bool.noConfusion (show true = false from h)) (fun _ => Eq.refl true) a h

theorem not_of (a : Bool) (h : a = false) : Bool.not a = true :=
  @Bool.rec (fun x => x = false → Bool.not x = true)
    (fun _ => Eq.refl true) (fun h => Bool.noConfusion h) a h

/-- What is known in an arm that is never taken proves anything. -/
theorem of_never (a b : Bool) (h : b = Bool.not b) : a = true :=
  @Bool.rec (fun x => x = Bool.not x → a = true)
    (fun h => Bool.noConfusion (show false = true from h)) (fun h => Bool.noConfusion (show true = false from h)) b h

/-! Comparisons are of `Nat`s, so these serve every type of integers. -/

theorem lt_of_not_le (a b : Nat) (h : Nat.ble b a = false) : Nat.blt a b = true :=
  Nat.ble_eq_true_of_le (Nat.lt_of_not_le fun r => Bool.noConfusion ((Nat.ble_eq_true_of_le r).symm.trans h))

theorem le_of_not_lt (a b : Nat) (h : Nat.blt b a = false) : Nat.ble a b = true :=
  Nat.ble_eq_true_of_le (Nat.le_of_not_lt fun r => Bool.noConfusion ((Nat.ble_eq_true_of_le r).symm.trans h))

theorem not_lt_of_le (a b : Nat) (h : Nat.ble b a = true) : Nat.blt a b = false :=
  Bool.eq_false_of_ne_true fun r => Nat.not_lt_of_le (Nat.le_of_ble_eq_true h) (Nat.le_of_ble_eq_true r)

theorem not_le_of_lt (a b : Nat) (h : Nat.blt b a = true) : Nat.ble a b = false :=
  Bool.eq_false_of_ne_true fun r => Nat.not_le_of_lt (Nat.le_of_ble_eq_true h) (Nat.le_of_ble_eq_true r)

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

theorem lt_of_not_le (a b : Int32) (h : le b a = false) : lt a b = true :=
  (lt_is a b).trans (Volute.lt_of_not_le (key (bits a)) (key (bits b)) ((le_is b a).symm.trans h))
theorem le_of_not_lt (a b : Int32) (h : lt b a = false) : le a b = true :=
  (le_is a b).trans (Volute.le_of_not_lt (key (bits a)) (key (bits b)) ((lt_is b a).symm.trans h))
theorem not_lt_of_le (a b : Int32) (h : le b a = true) : lt a b = false :=
  (lt_is a b).trans (Volute.not_lt_of_le (key (bits a)) (key (bits b)) ((le_is b a).symm.trans h))
theorem not_le_of_lt (a b : Int32) (h : lt b a = true) : le a b = false :=
  (le_is a b).trans (Volute.not_le_of_lt (key (bits a)) (key (bits b)) ((lt_is b a).symm.trans h))

/-! The laws of `i32` that a program's lemmas start from, in `library/laws.volute`. -/

theorem le_of_lt (a b : Int32) (h : lt a b = true) : le a b = true :=
  (le_is a b).trans (Nat.ble_eq_true_of_le (Nat.le_of_lt (Nat.le_of_ble_eq_true ((lt_is a b).symm.trans h))))
theorem le_trans (a b c : Int32) (h : le a b = true) (k : le b c = true) : le a c = true :=
  (le_is a c).trans (Nat.ble_eq_true_of_le (Nat.le_trans
    (Nat.le_of_ble_eq_true ((le_is a b).symm.trans h)) (Nat.le_of_ble_eq_true ((le_is b c).symm.trans k))))
theorem lt_of_lt_of_le (a b c : Int32) (h : lt a b = true) (k : le b c = true) : lt a c = true :=
  (lt_is a c).trans (Nat.ble_eq_true_of_le (Nat.lt_of_lt_of_le
    (Nat.le_of_ble_eq_true ((lt_is a b).symm.trans h)) (Nat.le_of_ble_eq_true ((le_is b c).symm.trans k))))
theorem lt_of_le_of_lt (a b c : Int32) (h : le a b = true) (k : lt b c = true) : lt a c = true :=
  (lt_is a c).trans (Nat.ble_eq_true_of_le (Nat.lt_of_le_of_lt
    (Nat.le_of_ble_eq_true ((le_is a b).symm.trans h)) (Nat.le_of_ble_eq_true ((lt_is b c).symm.trans k))))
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
