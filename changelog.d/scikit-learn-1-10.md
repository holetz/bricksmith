**Fixed**: the penalized model of the variable selection funnel works with scikit-learn 1.10, which removed the
`penalty` argument of `LogisticRegression`; earlier supported versions keep the same behavior.
