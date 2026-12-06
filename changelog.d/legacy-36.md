Static discovery follows `super().build(ctx)` and `super().run(ctx)` to the next project class in the linearization,
so literal reads inherited from a parent task class are inferred and need not be redeclared with `reads`.
