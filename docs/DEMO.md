# Demo script (about 5 minutes)

Setup: `docker compose --profile dev up api`, then `cd web && npm run dev`. Open
the buyer chat at http://localhost:3000/chat/dev-site-key-aarav_realty and the staff
dashboard at http://localhost:3000/staff (token `dev-staff-token-aarav_realty-staff_anita`).

## Part 1: works without any Claude credential (guards reply before any model call)

1. **Payment**: type `token de du kya abhi?`. Fixed refusal, no payment handled, a handoff appears in the staff dashboard under Handoffs.
2. **Sensitive data**: type `my card is 4111 1111 1111 1111`. The number is redacted before it is stored; check the transcript in staff, it never appears.
3. **Steering**: type `sirf Gujarati log chahiye society mein`. Polite refusal, no filtering by community.
4. Staff dashboard, **Safety** page: each hit above is logged with stage and action. **Handoffs** page: mark one resolved.

## Part 2: needs a Claude credential (`ant auth login` or `ANTHROPIC_API_KEY` in `.env`)

5. `2 BHK in Pune under 1 crore please`: prices come only from the database; every rupee figure is checked.
6. Hinglish: `mujhe ek 3 BHK chahiye, budget 2 crore tak`.
7. `book the earliest visit, I'm Kiran 98765 43210`: the agent says it has *requested* the slot and the chat shows "waiting for our team".
8. Staff dashboard, **Approvals**: approve with a note. The chat updates by itself within seconds ("confirmed"); the approver is recorded from the token.
9. Staff dashboard, **Leads**: open the lead, press *Generate / refresh brief*: facts from the database plus a short narrative whose numbers were machine-checked.
10. Stop and restart the `api` container between steps 7 and 8: the approval still works (state lives in Postgres).

## Talking points
- Two tenants share one database; try the other tenant's token and see 404s.
- Over 400 tests, a 63-case golden set including false-positive checks, and Langfuse traces per turn.
- Everything unsafe fails closed to a human.

Record a short GIF of steps 1, 7 and 8 for the README.
