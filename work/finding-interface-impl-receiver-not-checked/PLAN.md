# Plan (proposed, not started)

1. Regression first: `self: W` and `self: &mut W` for `&Self`, `self: W` for `&mut Self`, generic interface and parent method included.
2. Compare the receiver mode of the signature with the one in the interface where the parameter types are compared.
