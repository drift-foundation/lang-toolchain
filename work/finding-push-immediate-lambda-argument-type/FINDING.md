# Finding: `xs.push(<immediate lambda>)` types the lambda against the array

LANGUAGE_BUG (rejects a valid program). Found while working on `work/finding-array-mutator-argument-mutates-receiver`, on 2e6afaa4;
independent of it. Not fixed.

- **Observed:** with `var xs = [1,2,3];`, `xs.push((| | nothrow => { return 4; })());` is rejected: `return type 'Int' does not match declared
  type 'Array'`. With `| | nothrow -> Int =>` the message is `lambda return type Int does not match expected Array<Int>`.
- **Observed, control:** `xs.insert(0, (| | nothrow => { return 4; })());` compiles and runs; so does binding the result first.
- **Inferred:** the receiver's type, not the element type, reaches the argument as its expected type. The place was not searched.
