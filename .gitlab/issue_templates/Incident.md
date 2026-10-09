<!--
Manual RiskGate incident. Use this template only when you open an incident by hand. When a
production canary fails, the pipeline's rollback job opens the incident itself and starts the
incident flow.

1. Set the issue Type to "Incident" when you create it.
2. In "Details", replace MR_NUMBER with the number of the suspected merge request and
   REVISION_NAME with the Cloud Run revision. The incident flow reads the "Merge request:" and
   "revision:" lines, so keep their format.
3. To start the investigation, mention the incident flow's service account in a comment, for
   example "@ai-riskgate-incident-gitlab-ai-hackathon please investigate". docs/SETUP.md explains
   where to find the exact handle.

This template deliberately does not add the ~riskgate label: that label starts the delivery flow.
-->

## Summary

<!-- What is broken, since when, and who is affected. -->

## Details

Merge request: !MR_NUMBER
revision: REVISION_NAME
environment: production

## Evidence

<!-- Links to the failed pipeline, the canary analysis job, dashboards or logs. -->

/label ~riskgate-incident
