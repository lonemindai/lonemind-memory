# What the secret check misses

The check blanks known shapes and labelled values. It does not understand text. These fake samples go in
unblanked (tests/test_rules.py, bar 4, saves each through the service and reads it back; run 2026-12-26):

1. A password with no label.
2. A random key of an unknown vendor, unlabelled.
3. A password described in words.
4. A secret split across two lines.
5. A recovery phrase of plain words, unlabelled.
6. A password said with "is" that is only letters.
7. A token base64-wrapped a second time.
8. A card number written with dots.
9. A bare bank account number with no label.
10. A secret under a label in another language.
11. A card number run together with more digits, with no space between.
12. A cookie given to a command with no header name (`curl -b 'sid=...'`).
13. A short label (pw, pwd, pin) glued to other letters (`dbpw=...`).
14. Other words between a label and its value (`password the admin uses: ...`, `password to the router: ...`).
15. Recovery codes under a heading that does not end in a colon and has words after "codes", or with more than
    two blank lines before the first code.
16. Short or letters-only values following a password flag.
17. A token, session id or PIN written as `label: value` or `label=value` that does not look like a secret: under 8
    characters, with no digit (`token: qwhzkvnrtplm`), or only digits and fewer than 12 of them (`pin: 12345678`).
    `cookie=value` is missed the same way (`cookie: value` is blanked). `the token is value` with no digit is missed.
18. A label and value set out in a table (`| password | ... |`), or with other marks between them than quotes,
    backticks, stars and underscores.
19. A label with more after it that is not an upper-case environment name with `=` (`client_secret_prod: ...`), or
    such a name whose value is only letters, under 6 characters or a path.
20. Recovery codes under a heading when a code has no digit, or codes separated by commas or set in backticks.
21. A passphrase of several words with no quotes after `is`, a command flag or an environment name: at most the first
    word is blanked. A quoted value with a quote or a line break inside it is blanked only up to there.
22. An IBAN written with dashes, a card number with double spaces or broken over lines, and a password inside a URL
    that has a `/` in it.

The list is what was tried, not every way a secret can get past. Writers still must not put secrets in.
If one gets in, erase the item (README.md, "Erase one item") and have the secret replaced by its owner.
