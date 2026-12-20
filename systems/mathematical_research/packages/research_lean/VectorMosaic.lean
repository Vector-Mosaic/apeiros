/-!
# Two checkable collisions between sums of positive cubes

These declarations check the displayed witnesses only.
The companion Python searches check minimality separately.
-/

namespace VectorMosaic.Cubes

/-- Distinct positive pairs, sorted within each pair and by first coordinate. -/
def Collision (n a b c d : Nat) : Prop :=
  0 < a ∧ a < b ∧ a < c ∧ c < d ∧ a ^ 3 + b ^ 3 = n ∧ c ^ 3 + d ^ 3 = n

/-- All six pairwise tests, including the four across pairs. -/
def MutuallyCoprime (a b c d : Nat) : Prop :=
  Nat.gcd a b = 1 ∧ Nat.gcd a c = 1 ∧ Nat.gcd a d = 1 ∧
  Nat.gcd b c = 1 ∧ Nat.gcd b d = 1 ∧ Nat.gcd c d = 1

theorem first_witness : Collision 1729 1 12 9 10 := by
  unfold Collision
  decide

theorem separate_checks_miss_a_factor :
    Nat.gcd 1 12 = 1 ∧ Nat.gcd 9 10 = 1 ∧ Nat.gcd 12 9 = 3 ∧
    ¬ MutuallyCoprime 1 12 9 10 := by
  unfold MutuallyCoprime
  decide

theorem stronger_witness :
    Collision 4342914 23 163 121 137 ∧ MutuallyCoprime 23 163 121 137 := by
  unfold Collision MutuallyCoprime
  decide

end VectorMosaic.Cubes
