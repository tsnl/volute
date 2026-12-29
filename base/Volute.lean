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
Comparisons, bits and shifts are over `Nat`, whose operations nanoda computes itself. Lean's own (`Int32.land`) carry
proofs that would triple the base. `ofNat` keeps the low bits, so none of these needs a proof.
-/

namespace i32
def bits (a : Int32) : Nat := a.toBitVec.toNat
/-- The value plus 2147483648, so that the order of keys is the order of signed values. -/
def key (a : Int32) : Nat := Nat.mod (Nat.add (bits a) 2147483648) 4294967296
def lt (a b : Int32) : Bool := Nat.blt (key a) (key b)
def le (a b : Int32) : Bool := Nat.ble (key a) (key b)
def eq (a b : Int32) : Bool := Nat.beq (key a) (key b)
def and (a b : Int32) : Int32 := Int32.ofNat (Nat.land (bits a) (bits b))
def or (a b : Int32) : Int32 := Int32.ofNat (Nat.lor (bits a) (bits b))
def xor (a b : Int32) : Int32 := Int32.ofNat (Nat.xor (bits a) (bits b))
def not (a : Int32) : Int32 := Int32.ofNat (Nat.sub 4294967295 (bits a))
def shl (a b : Int32) : Int32 := Int32.ofNat (Nat.shiftLeft (bits a) (Nat.mod (bits b) 32))
/-- The shift that keeps the sign: the value is `key - 2147483648`, and 2147483648 divides by every count below 32. -/
def shr (a b : Int32) : Int32 :=
  Int32.ofNat (Nat.sub (Nat.add (Nat.shiftRight (key a) (Nat.mod (bits b) 32)) 4294967296)
    (Nat.shiftRight 2147483648 (Nat.mod (bits b) 32)))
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
