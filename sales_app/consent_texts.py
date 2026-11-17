"""The consent texts the ledger ships with, and the one helper that seeds them.

Data migrations seed lead_consent_texts (0058), but a database that outlives a
test run loses those rows: every TransactionTestCase ends with a flush, which
empties every managed table, data-migration rows included, and the CI database
is kept between runs and never re-migrated. So the rows are defined once, here,
and written by seed_texts() both from the migration and from the tests'
setUpTestData (ensure_seeded_consent_texts), so neither depends on the other
having run.

These rows are append-only (0057 triggers). Never edit an entry: new wording
is a new entry with a new version, added to a new list and a new migration.
"""

import hashlib

PLACEHOLDER_TEXTS = [
    {
        "version": "lead-mkt-v2-draft",
        "kind": "marketing_contact",
        "sha256": "f82be607fbc82d6ec37f7377725919ea1250bf2f2b302f71235ab825b842afde",
        "template": "By checking this box and clicking {BUTTON}, I agree that GoodLoan.ai (a DBA of OM Mortgage, LLC) may contact me about my loan inquiry and other mortgage products at the phone number and email address I provided, including calls and text messages made with an automatic telephone dialing system or an artificial or prerecorded voice. My consent is not a condition of any purchase or loan. Message frequency varies. Message and data rates may apply. Reply STOP to opt out of texts. {PRIVACY_LINK}",
        "notes": "PLACEHOLDER — COUNSEL WORDING REQUIRED. Copied verbatim from goodloanai-webapp-app src/app/layout/shared/lead-consent/lead-consent-texts.ts MARKETING_CONTACT_TEXT (WEB-03, PR #139).",
    },
    {
        "version": "lead-pull-v2-draft",
        "kind": "credit_pull",
        "sha256": "247eec1c4a329efbfb3003dc5bcd098970db76c271437c98c514f1c77050483e",
        "template": "By checking this box and clicking {BUTTON}, I authorize GoodLoan.ai (a DBA of OM Mortgage, LLC) to obtain my consumer credit report from one or more consumer reporting agencies through a soft inquiry, which does not affect my credit score, to evaluate my loan inquiry and prepare my personalized dashboard. This authorization covers only me. {PRIVACY_LINK}",
        "notes": "PLACEHOLDER — COUNSEL WORDING REQUIRED. Copied verbatim from goodloanai-webapp-app src/app/layout/shared/lead-consent/lead-consent-texts.ts CREDIT_PULL_TEXT (WEB-03, PR #139).",
    },
    {
        "version": "dashpull-PLACEHOLDER",
        "kind": "soft_pull_authorization",
        "sha256": "ea1716e68ae1cb9f9fb4fc903fd876ad56f7f1b9a4151d9ac67e6131544e4d10",
        "template": 'PLACEHOLDER — COUNSEL WORDING REQUIRED. By checking this box and selecting "Check your real balances", you authorize GoodLoan.ai to obtain your consumer credit report from a consumer reporting agency now, to update the balances and estimates shown on this page. This is a soft inquiry and does not affect your credit score.',
        "notes": "PLACEHOLDER — COUNSEL WORDING REQUIRED. Copied verbatim from goodloanai-webapp-app src/app/layout/pages/dashboard/services/soft-pull-authorization.ts SOFT_PULL_AUTHORIZATION (WEB-07); lambdas softPullRefresh CONSENT_TEXTS (LAM-06).",
    },
]

# Quick Register (Epic 1): the rep's sworn attestation that the borrower
# authorized the soft pull off-platform.
#
# 0061 seeded the draft, unapproved, with a placeholder banner.
REP_ATTESTATION_DRAFT_TEXTS = [
    {
        "version": "rep-attest-v1-draft",
        "kind": "rep_attestation",
        "sha256": "c57f9993851a22cc44cfb17249b31d928418ea6c0873cc093002024bfd35dffc",
        "template": "PLACEHOLDER — COUNSEL WORDING REQUIRED. I attest that the borrower named on this form personally authorized GoodLoan.ai (a DBA of OM Mortgage, LLC) to obtain their consumer credit report from a consumer reporting agency through a soft inquiry, which does not affect their credit score, to evaluate their loan inquiry; that they gave this authorization by the method I selected; that the evidence I attached or linked is a true, unaltered record of it; and that I understand GoodLoan relies on this statement as its permissible purpose for the inquiry.",
        "notes": "PLACEHOLDER — COUNSEL WORDING REQUIRED (counsel Q16). Rep attestation for Quick Register's rep-attested soft pull (Epic 1, decided by Salvador 2026-10-20).",
    },
]

# 0062: counsel cleared rep-attested consent (question 16), relayed by
# Salvador Casellas on 2026-10-20. Same wording as the draft, minus the
# placeholder banner -- so a new version with its own hash (sha256 is unique,
# and the draft row can neither be renamed nor deleted), inserted approved.
REP_ATTESTATION_APPROVED_BY = (
    "counsel clearance relayed by Salvador Casellas, 2026-10-20"
)
REP_ATTESTATION_V1_TEXTS = [
    {
        "version": "rep-attest-v1",
        "kind": "rep_attestation",
        "sha256": "a1fe8b8ea6f6686da5f6dbe459f192eb406ee533134fd7fd9a3602ff8e366958",
        "template": "I attest that the borrower named on this form personally authorized GoodLoan.ai (a DBA of OM Mortgage, LLC) to obtain their consumer credit report from a consumer reporting agency through a soft inquiry, which does not affect their credit score, to evaluate their loan inquiry; that they gave this authorization by the method I selected; that the evidence I attached or linked is a true, unaltered record of it; and that I understand GoodLoan relies on this statement as its permissible purpose for the inquiry.",
        "approved": True,
        "approved_by": REP_ATTESTATION_APPROVED_BY,
        "notes": (
            "Counsel clearance of rep-attested consent (question 16) relayed by "
            "Salvador Casellas, 2026-10-20. Wording of rep-attest-v1-draft without "
            "its placeholder banner."
        ),
    },
]

#: Every text a test may expect to find seeded, in migration order.
SEEDED_TEXTS = (
    PLACEHOLDER_TEXTS + REP_ATTESTATION_DRAFT_TEXTS + REP_ATTESTATION_V1_TEXTS
)


def seed_texts(model, texts):
    """Insert each text that is missing. Idempotent; never updates a row.

    `model` is the historical model inside a migration, or the real
    LeadConsentText elsewhere. A template that does not hash to its sha256
    raises, so a drifted copy can never be seeded.
    """
    for row in texts:
        digest = hashlib.sha256(row["template"].encode("utf-8")).hexdigest()
        if digest != row["sha256"]:
            raise ValueError(f"{row['version']}: template does not hash to sha256")
        if model.objects.filter(pk=row["version"]).exists():
            continue
        values = {"approved": False, **row}
        if values["approved"] and not values.get("approved_at"):
            # An insert, not an update: the 0057 trigger allows it.
            from django.utils import timezone

            values["approved_at"] = timezone.now()
        model.objects.create(**values)


def ensure_seeded_consent_texts():
    """Re-create any seeded text a flush removed. For tests' setUpTestData."""
    from sales_app.models import LeadConsentText

    seed_texts(LeadConsentText, SEEDED_TEXTS)
