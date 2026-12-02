"""Simulates an agent logging runs with the Python SDK.

    pip install ./sdk/python   (or the zip downloaded from the dashboard)
    QH_API_KEY=<your agent's key from the Connect tab> python examples/python_agent_demo.py
"""
import random
import time

from qualityhub import QualityHub

qh = QualityHub(agent_version="demo-v1")

COMPANIES = {
    "HubSpot": ("https://hubspot.com", "https://www.linkedin.com/company/hubspot"),
    "Salesforce": ("https://salesforce.com", "https://www.linkedin.com/company/salesforce"),
    "Snowflake": ("https://snowflake.com", "https://www.linkedin.com/company/3653845"),
    "Okta": ("https://okta.com", "https://www.linkedin.com/company/okta-inc-"),
}


@qh.trace(gold_key=lambda company: company)
def generate_context(company):
    time.sleep(random.uniform(0.05, 0.2))  # pretend to call the model
    website, linkedin = COMPANIES[company]
    return {"company": {"name": company, "website": website, "linkedin_url": linkedin,
                        "description": f"{company} builds software.", "icp_description": "Mid-market B2B"},
            "offerings": ["Product A", "Product B"]}


for _ in range(3):
    for c in COMPANIES:
        result = generate_context(c)

print("Local guardrail checks on the last result:")
for check in qh.evaluate_local(result):
    print(f"  {check['name']:30} {check['status']:8} {check['reason']}")

qh.flush()
print("Logged runs. Open the agent's Live monitoring tab.")
