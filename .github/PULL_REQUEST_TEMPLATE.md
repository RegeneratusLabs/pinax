## Summary

<!-- What changed and why? Link an issue if one exists. -->

## Tests

<!-- Commands you ran; paste the relevant result. CI runs ./scripts/check. -->

- [ ] `./scripts/check` passes
- [ ] Added/updated tests for behaviour changes (or explained why not)

## Data, security and egress checklist

- [ ] No API keys, private case data, real photos, weights, credentials or network secrets are included.
- [ ] No new remote provider call can happen without `PINAX_REMOTE_ROLES` permission and its API-key env variable.
- [ ] Local-only is still the default; any new data sent to a provider is documented.
- [ ] Single-model-slot ordering and process cleanup are preserved.
- [ ] Docs and `CHANGELOG.md` are updated when appropriate.

## Notes for reviewers
