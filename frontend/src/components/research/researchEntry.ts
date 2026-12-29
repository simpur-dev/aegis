import type { LocationQuery } from 'vue-router'

export function researchEntryFrom(query: LocationQuery) {
  const { run, region_code, hazard, from } = query
  if (typeof run === 'string' && /^run_[a-f0-9]{16}$/.test(run)) return { run }
  if (typeof region_code === 'string' && /^[0-9]{6}$/.test(region_code)) {
    return {
      regionCode: region_code,
      hazard: typeof hazard === 'string' ? hazard : '',
      origin: from === 'drill' ? '演练' : '上报',
    }
  }
  return {}
}
