# Analysis report: Bank

- Repository: `BankingSystem`
- Selected path: `src/Bank`
- Analysis status: **partial**
- Analyzed source files: 5
- Languages: java
- Selected tools: CodeGraphContext

## Graph summary

- Symbols: 52
- Relationships: 66
- Calls: 3
- Internal dependencies: 60
- Outgoing external references: 17
- Incoming external candidates: 9

## Main classes

- `BankAccount` — `BankAccount.java`:7
- `CurrentAccount` — `CurrentAccount.java`:3
- `SavingsAccount` — `SavingsAccount.java`:5
- `StudentAccount` — `StudentAccount.java`:3

## Main functions and methods

- `BankAccount` — `BankAccount.java`:20
- `deposit` — `BankAccount.java`:31
- `getbalance` — `BankAccount.java`:53
- `toString` — `BankAccount.java`:58
- `withdraw` — `BankAccount.java`:39
- `CurrentAccount` — `CurrentAccount.java`:12
- `SavingsAccount` — `SavingsAccount.java`:15
- `getNetBalance` — `SavingsAccount.java`:21
- `withdraw` — `SavingsAccount.java`:27
- `StudentAccount` — `StudentAccount.java`:10

## External reference limitations

- Incoming references are text matches for selected type names; they are candidates, not compiler-resolved references.

## Tool errors

- LSP: No language servers available for target languages: java
