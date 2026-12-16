# Development workflow

Follow these rules for every code change in this repo:

1. **Plan:** before writing any code, always team up with two `plan-reviewer`
   subagents to discuss the implementation plan. Then present the plan to the
   user and wait for their approval.
2. **Review:** once the plan is approved and the code changes are finished, ask
   the `code-reviewer` subagent to review the code. Fix anything necessary.
3. **Test:** after the review, ask the `test-auditor` subagent to test everything
   thoroughly, to ensure the updates work without any regression.
4. **Repeat:** whenever you modify the code, including fixes that come out of a
   review or test run, always call `code-reviewer` and `test-auditor` again to
   review and verify.
