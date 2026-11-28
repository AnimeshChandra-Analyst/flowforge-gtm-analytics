"""
Remove orphan records left behind by the November outage.

From 10 to 14 November the daily simulator created new companies in HubSpot
and Stripe, then crashed before saving them to the answer key. Because the
name generator only checks the answer key, it later reused some of those
names, which gave identity resolution two Stripe customers with the same
name and fanned out the account overview.

An orphan is anything in HubSpot or Stripe that is NOT in the answer key
(flowforge_sim.sim_accounts). Every real account is in the answer key, so
this only touches records the simulator lost track of.

What it does:
  - Stripe: deletes orphan customers. Stripe cancels their subscriptions
    automatically and keeps them as financial history, which the models
    already ignore (they start from HubSpot companies).
  - HubSpot: archives orphan companies.

Contacts are left alone on purpose. An orphan company shares its email
domain with the real company of the same name, so there's no safe way to
tell their contacts apart, and the overview already picks one contact per
domain.

Run it from the repo root. It shows the list first and does nothing unless
you type DELETE. Run extract and dbt afterwards so BigQuery catches up.
"""

import os

import stripe
from dotenv import load_dotenv
from google.cloud import bigquery
from hubspot import HubSpot

load_dotenv()

stripe.api_key = os.environ["STRIPE_SECRET_KEY"]
hubspot = HubSpot(access_token=os.environ["HUBSPOT_TOKEN"])
bq = bigquery.Client(project=os.environ["BQ_PROJECT"])

PROJECT = os.environ["BQ_PROJECT"]

ORPHAN_CUSTOMERS_SQL = f"""
select c.customer_id, c.customer_name, c.created_at
from `{PROJECT}.staging.stg_stripe__customers` c
where not exists (
    select 1 from `{PROJECT}.flowforge_sim.sim_accounts` s
    where s.stripe_customer_id = c.customer_id
)
order by c.created_at
"""

ORPHAN_COMPANIES_SQL = f"""
select h.company_id, h.company_name, h.created_at
from `{PROJECT}.staging.stg_hubspot__companies` h
where not exists (
    select 1 from `{PROJECT}.flowforge_sim.sim_accounts` s
    where cast(s.hubspot_company_id as string) = cast(h.company_id as string)
)
order by h.created_at
"""


def main() -> None:
    customers = list(bq.query(ORPHAN_CUSTOMERS_SQL).result())
    companies = list(bq.query(ORPHAN_COMPANIES_SQL).result())

    print(f"\nStripe customers not in the answer key: {len(customers)}")
    for row in customers:
        print(f"  {row.customer_id}  {row.customer_name:<24}  {row.created_at}")

    print(f"\nHubSpot companies not in the answer key: {len(companies)}")
    for row in companies:
        print(f"  {row.company_id}  {row.company_name:<24}  {row.created_at}")

    if not customers and not companies:
        print("\nNothing to clean up.")
        return

    print("\nCheck the dates above. They should all be from around 10 to 14 November.")
    answer = input("Type DELETE to remove all of these, anything else to stop: ")
    if answer.strip() != "DELETE":
        print("Stopped. Nothing was changed.")
        return

    deleted, failed = 0, 0
    for row in customers:
        try:
            stripe.Customer.delete(row.customer_id)
            deleted += 1
            print(f"  deleted Stripe customer {row.customer_id} ({row.customer_name})")
        except Exception as error:
            failed += 1
            print(f"  FAILED Stripe customer {row.customer_id}: {error}")

    for row in companies:
        try:
            hubspot.crm.companies.basic_api.archive(company_id=str(row.company_id))
            deleted += 1
            print(f"  archived HubSpot company {row.company_id} ({row.company_name})")
        except Exception as error:
            failed += 1
            print(f"  FAILED HubSpot company {row.company_id}: {error}")

    print(f"\nDone. {deleted} removed, {failed} failed.")
    print("Next: python scripts/extract.py, then dbt snapshot, dbt run, dbt test.")


if __name__ == "__main__":
    main()