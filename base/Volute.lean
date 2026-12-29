/-
What the kernel is told about the compiler's primitives, where Lean's own library does not say it already.
No proof here is made by a tactic: the lemmas that tactics cite would come into the export with it.
`noncomputable`: Lean is asked to check these definitions, not to compile them.
-/
noncomputable section
namespace Volute

universe u

/-! `if`, `and` and `or`: what one side of a test may use is a function of the fact that the test came out its way. -/

def ite {R : Sort u} (test : Bool) (yes : test = true → R) (no : test = false → R) : R :=
  @Bool.rec (fun b => test = b → R) no yes test (Eq.refl test)

def bool.eq (a b : Bool) : Bool := @Bool.rec (fun _ => Bool) (Bool.not b) b a

/-!
Arithmetic, comparisons, bits and shifts are over `Nat`, whose operations the kernel computes itself on numbers.
Lean's own (`Int32.land`) carry proofs that would triple the base. `ofNat` keeps the low bits, so none of these needs
a proof.

Each waits until its operands are numbers. Given a number and something it does not know, such as the result of a
function that calls itself, the kernel would unfold `Nat.add` and count the number down one at a time, 2147483648
deep. So a literal stands on the left of `Nat.add`, which counts down its right, and an operator goes through `known`.
-/

namespace i32
def bits (a : Int32) : Nat := a.toBitVec.toNat
/-- The value plus 2147483648, so that the order of keys is the order of signed values. -/
def key (a : Int32) : Nat := Nat.mod (Nat.add 2147483648 (bits a)) 4294967296
/-- `k` of `n` once `n` is a number, and stuck until then. -/
def known {R : Type} (n : Nat) (k : Nat → R) : R := @Nat.rec (fun _ => R) (k 0) (fun m _ => k (Nat.succ m)) n
def both (a b : Int32) (k : Nat → Nat → Nat) : Int32 :=
  known (bits a) fun x => known (bits b) fun y => Int32.ofNat (k x y)
def add (a b : Int32) : Int32 := both a b Nat.add
def sub (a b : Int32) : Int32 := both a b fun x y => Nat.sub (Nat.add 4294967296 x) y
def mul (a b : Int32) : Int32 := both a b Nat.mul
def lt (a b : Int32) : Bool := Nat.blt (key a) (key b)
def le (a b : Int32) : Bool := Nat.ble (key a) (key b)
def eq (a b : Int32) : Bool := Nat.beq (key a) (key b)
def and (a b : Int32) : Int32 := both a b Nat.land
def or (a b : Int32) : Int32 := both a b Nat.lor
def xor (a b : Int32) : Int32 := both a b Nat.xor
def not (a : Int32) : Int32 := known (bits a) fun x => Int32.ofNat (Nat.sub 4294967295 x)
def shl (a b : Int32) : Int32 := both a b fun x y => Nat.shiftLeft x (Nat.mod y 32)
/-- The shift that keeps the sign: a negative number's bits are first given 32 ones above them, which shift in. -/
def shr (a b : Int32) : Int32 := both a b fun x y =>
  Nat.shiftRight (Nat.add x (Nat.mul 18446744069414584320 (Nat.shiftRight x 31))) (Nat.mod y 32)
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

end Volute
