import $ from 'jquery'

const INTERVAL = 2000
const KEPT = 5000 // messages in the page, as many as namer keeps
const COLORS = { SUCCESS: 'text-success', WARNING: 'text-warning-emphasis', ERROR: 'text-danger', CRITICAL: 'text-danger', DEBUG: 'text-muted' }

if ($('#log').length) {
  startLog()
}

function startLog () {
  const box = $('#logEntries')[0]
  const state = $('#logState')
  const query = $('#logQuery')
  const level = $('#logLevel')
  const button = $('#logFollow')

  let last = 0
  let run = ''
  let paused = false
  let shown = 0

  function fits (row) {
    return Number(row.dataset.severity) >= Number(level.val()) && row.textContent.toLowerCase().includes(query.val().trim().toLowerCase())
  }

  function toRow (entry) {
    const row = document.createElement('div')
    row.className = `log-entry ${COLORS[entry.level] || ''}`
    row.dataset.severity = entry.severity
    row.textContent = `${entry.time}  ${entry.level.padEnd(8)}  ${entry.text}` // file names are text, never HTML
    row.hidden = !fits(row)
    return row
  }

  function count () {
    shown = 0
    for (const row of box.children) {
      shown += row.hidden ? 0 : 1
    }
  }

  function showState () {
    count()
    state.removeClass('text-danger').addClass('text-muted').text(`${paused ? 'Paused' : 'Live'} · ${shown} of ${box.children.length} messages`)
  }

  function toEnd () {
    box.scrollTop = box.scrollHeight
  }

  async function load () {
    // who scrolled up reads something: it stays where it is
    const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 40
    const response = await fetch(`./api/v1/log?after=${last}&run=${run}`)
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`)
    }
    const data = await response.json()
    if (paused) {
      return // meanwhile: they are fetched when it goes on
    }
    if (run && run !== data.run) {
      const line = document.createElement('div')
      line.className = 'log-entry log-restart'
      line.dataset.severity = 100
      line.textContent = 'namer was started again'
      box.append(line)
    }
    const first = !run
    run = data.run
    last = data.last
    box.append(...data.entries.map(toRow))

    const height = box.scrollHeight
    while (box.children.length > KEPT) {
      box.firstChild.remove()
    }
    if (first || atEnd) {
      toEnd()
    } else {
      box.scrollTop -= height - box.scrollHeight
    }
    showState()
  }

  async function tick () {
    try {
      if (!paused && !document.hidden) {
        await load()
      }
    } catch {
      if (!paused) {
        state.removeClass('text-muted').addClass('text-danger').text('No connection to namer, trying again')
      }
    }
    setTimeout(tick, INTERVAL)
  }

  function filter () {
    for (const row of box.children) {
      row.hidden = !fits(row)
    }
    toEnd()
    showState()
  }

  query.on('input', filter)
  level.on('change', filter)
  button.on('click', function () {
    paused = !paused
    button.text(paused ? 'Continue' : 'Pause').attr('aria-pressed', String(!paused)).toggleClass('btn-primary', !paused).toggleClass('btn-warning', paused)
    showState()
  })

  tick()
}
