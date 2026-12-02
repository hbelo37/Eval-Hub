// Simulates a search agent logging runs with the JavaScript SDK.
//   npm install ./sdk/js   (or the zip downloaded from the dashboard)
//   QH_API_KEY=<your agent's key from the Connect tab> node examples/js_agent_demo.js
const { QualityHub } = require('qualityhub');

const qh = new QualityHub({ agentVersion: 'demo-v1' });

async function search(query) {
  await new Promise((r) => setTimeout(r, 50 + Math.random() * 300));
  const pool = ['HubSpot', 'Salesforce', 'Zendesk', 'Freshworks', 'Pipedrive'];
  return { results: pool.sort(() => Math.random() - 0.5).slice(0, 3), filters: { industry: 'software' } };
}

const tracedSearch = qh.trace(search, { goldKey: (q) => q });

(async () => {
  for (const q of ['crm tools', 'helpdesk software', 'crm tools', 'sales pipeline apps']) await tracedSearch(q);
  await qh.shutdown();
  console.log('Logged runs. Open AI Search > Live monitoring.');
})();
