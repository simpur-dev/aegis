# Taste

## Engineering constraints

- Frontend work must be grounded in the real backend: never modify backend code, never invent fields/params/statuses/run results that the backend doesn't have, and never simulate state with frontend mock data — explicitly align frontend with actual Manager/State/Schema/API contracts. Confidence: 0.85
- Prefers embedding/reusing existing components, agents and config panels instead of adding new ones ("不要新增") — extend what exists rather than introducing parallel implementations. Confidence: 0.7
