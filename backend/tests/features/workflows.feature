Feature: AppSec adjudication workflows
  @P0
  Scenario: A model cannot read outside its workspace
    Given a workspace containing an allowed file and a link to an off-root sentinel
    When a scripted judge requests both files through its code tools
    Then the off-root read is refused and the allowed file is returned

  @P0
  Scenario: Failed clone leaves the previous snapshot intact
    Given a previously synchronized repository
    When its clone subprocess times out during a resync
    Then the repository reports an error and preserves its previous snapshot
    And another resync can replace it

  @P1
  Scenario: Add, synchronize, label and remove a repository
    Given a project and a clone subprocess that produces a known snapshot
    When a repository is added, labeled and removed through the API
    Then the API reports the stored commit and role before removing the clone

  @P0
  Scenario: A failed rebuttal keeps the initial verdict
    Given two scripted judges with conflicting initial verdicts
    When one judge fails during rebuttal and the other stands by its verdict
    Then the initial verdict survives and the finding needs human review

  @P0
  Scenario: A second request does not duplicate active adjudication
    Given an adjudication held open by a provider double
    When the same finding is submitted again
    Then no duplicate starts and the original can finish

  @P1
  Scenario: Rebuttals can resolve a disagreement
    Given two scripted judges with conflicting initial verdicts
    When the skeptical judge changes its verdict during rebuttal
    Then both initial verdicts and rebuttal transcripts are retained and consensus is reached

  @P1
  Scenario: When both judges fail the finding is retryable
    Given two mock judges that initially fail
    When adjudication fails and the restored judges retry pending findings
    Then the failed run is safe to display and the retry completes

  @P0
  Scenario: Model-key rotation fails without changing durable state
    Given a model with its own app-made key
    When replacing the environment file fails during key rotation
    Then the API reports a safe error and all previous key state remains intact

  @P1
  Scenario: Only the last release clears a shared app-made key
    Given two models sharing an app-made key
    When the first model is repointed and the second model clears its key
    Then the shared key is removed only after its last use and other settings remain

  @P1
  Scenario: A failed re-review does not approve the revised patch
    Given a reviewer that requests changes but fails on re-review
    When a mock remediator submits a revision
    Then the revised patch is downloadable but not approved and the checkout is unchanged

  @P1
  Scenario: Human overrides determine which findings get bulk fixes
    Given two opposite adjudications overruled by a human
    When bulk remediation is requested for true positives
    Then only the human-confirmed finding receives a fix

  @P1
  Scenario: The scoreboard uses the latest completed run and respects review clears
    Given one reviewed finding with a completed run and a newer failed run
    When its scores are read before and after a successful rerun and review clear
    Then the scoreboard selects the latest completed result and then excludes the cleared review

  @P2
  Scenario: A failed model probe is explained without echoing the credential
    Given a configured model whose mock provider rejects a probe
    When the model test endpoint is called
    Then it reports a safe connectivity failure

  @P2
  Scenario: The built dashboard and its local API support a complete mock adjudication
    Given a built dashboard mounted by FastAPI with mock judges
    When a finding is added and adjudicated through the same server that delivers the dashboard
    Then the dashboard and its bundle are served and the finding detail contains both verdicts
