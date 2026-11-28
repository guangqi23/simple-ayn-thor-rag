// Fetch EmuReady handheld compatibility reports for a device from the public API.
//
//   node fetch-reports.mjs                      all "AYN Thor" reports, without settings
//   node fetch-reports.mjs --details            also fetch each report's settings (slow)
//   node fetch-reports.mjs --device "AYN Odin"  another device
//   node fetch-reports.mjs --limit 50           only the first 50 listed reports
//
// Output goes to ./data. With --details, progress is saved, so rerunning resumes.
import { appendFile, mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { setTimeout as sleep } from 'node:timers/promises'
import { parseArgs } from 'node:util'

const BASE_URL = 'https://www.emuready.com/api/mobile/trpc'
// The server allows 100 requests per 3 minutes per IP (one every 1.8s).
const INTERVAL_MS = 2000
const MAX_ATTEMPTS = 5

const { values: args } = parseArgs({
  options: {
    device: { type: 'string', default: 'AYN Thor' },
    details: { type: 'boolean', default: false },
    limit: { type: 'string' },
  },
})

const limit = args.limit === undefined ? Infinity : Number(args.limit)
if (limit !== Infinity && !(Number.isInteger(limit) && limit > 0)) {
  throw new Error('--limit must be a positive whole number')
}

let lastRequestAt = 0

async function query(procedure, input) {
  const url = new URL(`${BASE_URL}/${procedure}`)
  url.searchParams.set('input', JSON.stringify({ json: input }))

  for (let attempt = 1; ; attempt++) {
    await sleep(Math.max(0, lastRequestAt + INTERVAL_MS - Date.now()))
    lastRequestAt = Date.now()

    let response
    try {
      response = await fetch(url, { signal: AbortSignal.timeout(30_000) })
    } catch (error) {
      if (attempt >= MAX_ATTEMPTS) throw error
      await sleep(5000 * attempt)
      continue
    }

    if (response.ok) return (await response.json()).result.data.json

    const retryable = response.status === 429 || response.status >= 500
    if (!retryable || attempt >= MAX_ATTEMPTS) {
      throw new Error(`${procedure} failed: HTTP ${response.status}`)
    }
    const waitSeconds = Number(response.headers.get('retry-after')) || 5 * attempt
    console.log(`HTTP ${response.status}, retrying in ${waitSeconds}s`)
    await sleep(waitSeconds * 1000)
  }
}

async function findDevices(name) {
  const [brand, ...modelWords] = name.toLowerCase().split(/\s+/)
  const model = modelWords.join(' ')
  const result = await query('devices.get', { search: model || brand, limit: 1000 })

  return result.devices.filter((device) => {
    const fullName = `${device.brandName} ${device.modelName}`.toLowerCase()
    const wanted = name.toLowerCase()
    return fullName === wanted || fullName.startsWith(`${wanted} `)
  })
}

async function listReports(deviceIds) {
  // Keyed by ID because new reports can shift page boundaries during the run.
  const reports = new Map()

  for (let page = 1; ; page++) {
    const result = await query('listings.get', { deviceIds, page, limit: 50 })
    for (const report of result.listings) reports.set(report.id, report)
    console.log(`Page ${page}/${result.pagination.pages}: ${reports.size} reports`)
    if (!result.pagination.hasNextPage || reports.size >= limit) {
      return [...reports.values()].slice(0, limit)
    }
  }
}

// Keeps the compatibility data and leaves out user accounts and comments.
function toRecord(report) {
  return {
    id: report.id,
    createdAt: report.createdAt,
    game: report.game?.title,
    system: report.game?.system?.name,
    device: `${report.device?.brand?.name} ${report.device?.modelName}`,
    emulator: report.emulator?.name,
    performance: report.performance?.label,
    performanceRank: report.performance?.rank,
    notes: report.notes,
    upVotes: report.upVotes,
    downVotes: report.downVotes,
    successRate: report.successRate,
  }
}

function toSettings(report) {
  return report.customFieldValues.map((field) => {
    const definition = field.customFieldDefinition
    const option = Array.isArray(definition.options)
      ? definition.options.find((candidate) => candidate.value === field.value)
      : undefined

    return {
      category: definition.category?.name ?? null,
      name: definition.name,
      label: definition.label,
      value: field.value,
      displayValue: option?.label ?? field.value,
    }
  })
}

async function readCache(path) {
  const cache = new Map()
  const text = await readFile(path, 'utf8').catch((error) => {
    if (error.code === 'ENOENT') return ''
    throw error
  })

  for (const line of text.split('\n')) {
    if (!line) continue
    try {
      const entry = JSON.parse(line)
      cache.set(entry.id, entry.settings)
    } catch {
      // An interrupted run can leave a partial last line; it is fetched again.
    }
  }
  return cache
}

async function addSettings(records, cachePath) {
  const cache = await readCache(cachePath)
  const missing = records.filter((record) => !cache.has(record.id))
  const minutes = Math.ceil((missing.length * INTERVAL_MS) / 60_000)
  console.log(`Fetching settings for ${missing.length} reports (about ${minutes} min)`)
  // Start on a fresh line in case the previous run stopped mid-write.
  await appendFile(cachePath, '\n')

  let done = 0
  let failed = 0
  for (const record of missing) {
    try {
      const report = await query('listings.byId', { id: record.id })
      if (report) {
        const settings = toSettings(report)
        cache.set(record.id, settings)
        await appendFile(cachePath, `${JSON.stringify({ id: record.id, settings })}\n`)
      }
    } catch (error) {
      failed++
      console.warn(`${record.id}: ${error.message}`)
    }
    done++
    if (done % 50 === 0) console.log(`Settings: ${done}/${missing.length}`)
  }

  if (failed) console.warn(`${failed} reports failed; run again to retry them`)
  // null means the settings were not fetched; [] means the report has none.
  return records.map((record) => ({ ...record, settings: cache.get(record.id) ?? null }))
}

const devices = await findDevices(args.device)
if (devices.length === 0) throw new Error(`No device matches "${args.device}"`)
console.log(`Devices: ${devices.map((d) => `${d.brandName} ${d.modelName}`).join(', ')}`)

const dataDir = join(import.meta.dirname, 'data')
await mkdir(dataDir, { recursive: true })
const slug = args.device.toLowerCase().replace(/[^a-z0-9]+/g, '-')
const outputPath = join(dataDir, `${slug}-reports${args.limit ? `-${limit}` : ''}.json`)

let records = (await listReports(devices.map((d) => d.id))).map(toRecord)
if (args.details) records = await addSettings(records, join(dataDir, `${slug}-settings.jsonl`))

await writeFile(outputPath, JSON.stringify(records, null, 2))
console.log(`Saved ${records.length} reports to ${outputPath}`)
