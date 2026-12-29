# Flash Paryaj cross-service staging

## Scope
This is code for isolated testing. The currently deployed game and wallet services must not be changed to these branches until a separate test environment and release checks are ready. No real payout is sent. Stake caps of 100 HTG / 5 USD and withdrawal caps of 25–1000 HTG are simulation safeguards, not the owner's final product limits.

- Game: `feature/flash-paryaj-game` in gomoku-server
- Wallet: `feature/flash-paryaj-ledger` in mr-jery-wallet
- Web: `feature/flash-paryaj-ui` in gomoku-web

## Test configuration (no production credentials)
- Use independent PostgreSQL databases, test accounts and a single game-server instance. Do not clone live customer data or use production accounts. The current game URL in the frontend is production-facing; point the test preview at its independent game host before logging in. Keep existing production deployments untouched.
- Wallet: `MRJERY_SIMULATED_MODE=true`, `PARYAJ_TEST_ENABLED=true`, `PARYAJ_INTERNAL_SECRET` (a separately generated >=32-character secret), and a dedicated test database.
- Game: `GOMOKU_MODE=test`, `PARYAJ_GAME_TEST_ENABLED=true`, `PARYAJ_TEST_PLAYER_IDS` (at least two numeric test IDs), the same new internal secret, and `PARYAJ_WALLET_TEST_URL`. The initial transport only permits the named existing test Wallet hostname; before using it, confirm it is isolated from production and any other active workflow, or adjust the host allow-list for a dedicated new test service. Do not enable these settings on the current public game server.
- Confirm test-account 18+ flags, seed simulated balances, run two-browser tests. Each player must accept the same stake/currency/fee terms; the game cannot start before wallet reservation succeeds.
- For a completed series: win = 10% total pot, draw = 5% each stake; identical returns on draw, rounded down per stake. No result from a client is accepted. Voluntary leave or reconnect-grace expiration with a connected opponent is a win for that opponent. Both disconnected or lost server state without a verified result remains in review; a reservation that never starts a match is refunded without charge. Pending final result is retried after restart.
- Paryaj test rooms do not affect ELO. Reset, undo and rematch are disabled for wagers until a new independent consent/reservation is supported.
- Withdrawal: only HTG to simulated MonCash/NatCash; quote shows received amount, provider-simulated fee and total debit before confirmation. The actual Tranzak adapter is prepared but not wired to live routes; do not provide production keys to test services.

## Tests
Game: python -m unittest -v test_paryaj_game.py
Wallet: python -m unittest -v test_paryaj_ledger.py test_paryaj_withdrawals.py test_tranzak_payout_adapter.py
Cross-repository: PYTHONPATH=/path/to/mr-jery-wallet python -m unittest -v test_paryaj_end_to_end.py
These are SQLite/mocked transport tests and do not test PostgreSQL locking, actual WebSocket flow, actual Tranzak or a running deployment.

## Production blockers
- Confirm legal/merchant permissions, eligible jurisdictions, KYC/age checks beyond self-attestation where required, responsible play limits/exclusion, AML/fraud controls and final stake limits.
- Use durable server ownership and authenticated sessions across workers, persist board/results or provide an audited administrator reconciliation workflow for interrupted/ambiguous reservations. Existing prototype uses single-process in-memory gameplay plus durable escrow/outbox. Operator review/refund UI and release workflow are not implemented.
- Test PostgreSQL concurrency with FX, deposits, payouts and webhook deliveries; test database restarts and race conditions, both account roles, reconnect, and exact fee disclosures. Verify all other game features unchanged on mobile/desktop.
- Connect real provider authorization and send to a production withdrawal ledger using encrypted short-lived provider authorization storage, verified account ownership, eligibility, rate limits and signed webhook or authenticated status reconciliation. Ask for a real provider-approved fee quote (no fixed fee assumption). A pending/ambiguous transfer must never authorize a replacement or refund prematurely. Provider payout fees are charged to the withdrawing player after explicit consent; USD must be converted to HTG via confirmed FX first.
- Confirm the production wallet account identity mapping, prevent stale or simulated settings from entering live builds, and obtain explicit reviewed release. Preserve all existing wallet balances and reconcile real liabilities against available provider reserves.
