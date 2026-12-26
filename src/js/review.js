import $ from 'jquery'
import { Modal } from 'bootstrap'

const review = $('#review')

if (review.length) {
  startReview()
}

function startReview () {
  const movies = $('#reviewMovies')
  const submit = $('#reviewSubmit')
  const controls = { query: $('#reviewQuery'), show: $('#reviewShow'), sort: $('#reviewSort'), per_page: $('#reviewPerPage') }
  const path = new URL(window.document.URL).pathname
  const marksKey = `namer.review.marks:${path}`
  const viewKey = `namer.review.view:${path}`
  const fromLog = new WeakMap() // what the log said about a movie, while the results of a search are shown

  let marks = read(marksKey) || {}
  let page = 1
  let loading = 0 // number of the last request, answers to older ones come too late
  let polling
  let opened = false
  let submitting = false

  // Left by the page before this one, if it was loaded again because namer was updated
  const reloadKey = `namer.review.reload:${path}`
  const reloaded = readReload()
  if (reloaded.query !== undefined) {
    controls.query.val(reloaded.query)
    page = reloaded.page
    writeReload({ assets: reloaded.assets })
  }

  const view = read(viewKey) || {}
  for (const name of ['sort', 'per_page', 'show']) {
    if (view[name] && controls[name].find('option').filter((_, option) => option.value === view[name]).length) {
      controls[name].val(view[name])
    }
  }

  function read (key) {
    try {
      return JSON.parse(localStorage.getItem(key))
    } catch { // storage unavailable or damaged
      return null
    }
  }

  function write (key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value))
    } catch { // storage unavailable: kept until the page is left
    }
  }

  function readReload () {
    try {
      return JSON.parse(sessionStorage.getItem(reloadKey)) || {}
    } catch {
      return {}
    }
  }

  function writeReload (value) {
    try {
      sessionStorage.setItem(reloadKey, JSON.stringify(value))
      return true
    } catch {
      return false
    }
  }

  function isOutdated (assets) {
    return Boolean(assets) && assets !== review[0].dataset.assets
  }

  // The new HTML needs the new script and style sheet. Once for each update, whatever a proxy in between answers
  function reload (assets) {
    if (readReload().assets === assets || !writeReload({ assets, query: controls.query.val(), page })) {
      return false
    }
    window.location.reload()
    return true
  }

  // Another tab may have marked or submitted something: change what is stored now, not what was read once
  function changeMarks (change) {
    marks = read(marksKey) || marks
    change(marks)
    write(marksKey, marks)
    showMarks()
  }

  async function post (url, data) {
    const response = await fetch(`./api/v1/${url}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) })
    if (!response.ok) {
      const error = new Error(`HTTP ${response.status}`)
      error.answered = true
      throw error
    }
    return response.json()
  }

  function sectionOf (file) {
    return movies.children('section').filter((_, section) => section.dataset.file === file)
  }

  function toSubmit () {
    return Object.entries(marks).filter(([, mark]) => mark.choice === 'scene' || mark.choice === 'delete')
  }

  function showMarks () {
    movies.children('section').each(function () {
      const mark = marks[this.dataset.file]
      const section = $(this)
      section.toggleClass('is-marked', mark?.choice === 'scene').toggleClass('is-none', mark?.choice === 'none').toggleClass('is-delete', mark?.choice === 'delete')
      section.find('.choice').each(function () {
        const chosen = mark?.choice === this.dataset.choice && (mark.choice !== 'scene' || mark.scene_id === this.dataset.sceneId)
        this.setAttribute('aria-pressed', String(chosen))
        $(this).toggleClass('active', chosen && this.dataset.choice !== 'scene')
        if (chosen) { // also when it is not among the first ones
          $(this).closest('.review-scene').removeClass('d-none')
        }
      })
    })
    const count = toSubmit().length
    submit.prop('disabled', submitting || !count).find('span').text(count)
  }

  function showError (text) {
    $('#reviewErrors').empty()
    if (text) {
      $('<div class="alert alert-danger" role="alert"></div>').text(text).appendTo('#reviewErrors')
    }
  }

  async function load (toTop = false, mayReload = true) {
    const current = ++loading
    clearTimeout(polling)
    marks = read(marksKey) || marks
    write(viewKey, { sort: controls.sort.val(), per_page: controls.per_page.val(), show: controls.show.val() })
    movies.attr('aria-busy', 'true').addClass('opacity-50')
    try {
      const data = await post('review', {
        page,
        per_page: Number(controls.per_page.val()),
        sort: controls.sort.val(),
        show: controls.show.val(),
        query: controls.query.val(),
        fresh: !opened,
        marks: Object.fromEntries(Object.entries(marks).map(([file, mark]) => [file, { size: mark.size, choice: mark.choice }]))
      })
      if (current !== loading) {
        return false
      }
      if (mayReload && isOutdated(data.assets) && reload(data.assets)) {
        return false
      }
      opened = true
      page = data.page
      movies.html(data.html)
      $('#reviewPosition').text(`Page ${data.page} of ${data.pages}, ${data.total} files`)
      $('#reviewPrevious').prop('disabled', data.page <= 1)
      $('#reviewNext').prop('disabled', data.page >= data.pages)
      changeMarks(marks => data.dropped.forEach(file => delete marks[file]))
      if (toTop) {
        window.scrollTo(0, 0)
      }
      poll(current)
      return true
    } catch {
      if (current === loading) {
        showError('The files could not be loaded, the log of namer tells why.')
      }
      return false
    } finally {
      if (current === loading) {
        movies.removeAttr('aria-busy').removeClass('opacity-50')
      }
    }
  }

  // Asks for the pictures not there yet, until each is there or known to be missing
  async function poll (current) {
    const waiting = movies.find('.review-still:not(.done)').closest('section')
    if (current !== loading || !waiting.length) {
      return
    }
    try {
      const states = await post('stills', { files: waiting.get().map(section => section.dataset.file) })
      if (current !== loading) {
        return
      }
      waiting.each(function () {
        const { file, version } = this.dataset
        $(this).find('.review-still:not(.done)').each(function () {
          const state = states[file]?.[this.dataset.number] || 'missing'
          if (state === 'waiting') {
            return
          }
          $(this).addClass('done').removeClass('placeholder-glow').empty()
          if (state === 'ready') {
            $('<img loading="lazy" alt="Still">').attr('src', `./api/v1/still?file=${encodeURIComponent(file)}&number=${this.dataset.number}&v=${version}`).appendTo(this)
          }
        })
      })
    } catch { // namer may be restarting
    }
    if (current === loading) {
      polling = setTimeout(() => poll(current), 2000)
    }
  }

  async function search (section, data) {
    const box = section.find('.review-candidates')
    const buttons = section.find('.review-search button:not(.choice)')
    if (!fromLog.has(section[0])) {
      fromLog.set(section[0], box.html())
    }
    buttons.prop('disabled', true)
    box.html('<div class="spinner-border spinner-border-sm" role="status"><span class="visually-hidden">Searching</span></div>')
    try {
      const found = await post('review_search', { file: section[0].dataset.file, ...data })
      box.html(found.html)
      if (isOutdated(found.assets)) { // loading it again would lose what was found
        $('<p class="small text-muted mt-2 mb-0">namer was updated, please load this page again.</p>').appendTo(box)
      }
    } catch {
      box.html($('<div class="alert alert-danger mb-0 py-2" role="alert"></div>').text('The search failed, the log of namer tells why.'))
    }
    buttons.prop('disabled', false).filter('.back').removeClass('d-none')
    showMarks()
  }

  async function submitMarks () {
    submitting = true
    showError('')
    let stopped = false
    const messages = []
    try {
      for (const [file, mark] of toSubmit()) {
        const section = sectionOf(file)
        let done = false
        try {
          done = mark.choice === 'delete' ? await post('delete', { file }) : await post('rename', { file, scene_id: mark.scene_id })
        } catch (error) {
          if (!error.answered) { // unknown whether it arrived: the next load drops the marks of files that are gone
            stopped = true
            break
          }
        }
        if (done === true) {
          if ($('#videoPlayer').data('file') === file) {
            $('#videoPlayerClose').trigger('click')
          }
          section.remove()
          changeMarks(marks => delete marks[file])
        } else {
          messages.push(`${file} could not be ${mark.choice === 'delete' ? 'deleted' : 'renamed'}.`)
        }
      }
    } finally {
      submitting = false
    }
    if (stopped) {
      messages.push('The connection to namer was lost. What was not submitted yet is still marked.')
    }
    if (!await load(true, false)) { // the messages have to stay
      showMarks()
    }
    if (messages.length) {
      showError(messages.join(' '))
    }
  }

  movies.on('click', '.choice', function () {
    const { file, size } = this.closest('section').dataset
    const { choice, sceneId } = this.dataset
    const chosen = this.getAttribute('aria-pressed') === 'true'
    changeMarks(function (marks) {
      if (chosen) {
        delete marks[file]
      } else {
        marks[file] = { size: Number(size), choice, ...(choice === 'scene' ? { scene_id: sceneId } : {}) }
      }
    })
  })

  movies.on('click', '.show-more', function () {
    $(this).prev().find('.more').removeClass('d-none')
    $(this).remove()
  })

  movies.on('submit', '.review-search', function (e) {
    e.preventDefault()
    const query = $(this).find('input').val().trim()
    if (query) {
      search($(this).closest('section'), { query })
    }
  })

  movies.on('click', '.phash', function () {
    search($(this).closest('section'), { phash: true })
  })

  movies.on('click', '.back', function () {
    const section = $(this).addClass('d-none').closest('section')
    section.find('.review-candidates').html(fromLog.get(section[0]))
    showMarks()
  })

  movies.on('click', '.review-still img', function () {
    $('#reviewPicture img').attr('src', this.src)
    Modal.getOrCreateInstance('#reviewPicture').show()
  })

  let typing
  controls.query.on('input', function () {
    clearTimeout(typing)
    typing = setTimeout(function () {
      page = 1
      load()
    }, 400)
  })

  for (const name of ['show', 'sort', 'per_page']) {
    controls[name].on('change', function () {
      page = 1
      load()
    })
  }

  $('#reviewPrevious').on('click', function () {
    page--
    load(true)
  })

  $('#reviewNext').on('click', function () {
    page++
    load(true)
  })

  submit.on('click', async function () {
    showError('')
    if (!await load(false, false)) { // drops the marks of files that are gone or were replaced
      return
    }
    const chosen = toSubmit()
    const deletes = chosen.filter(([, mark]) => mark.choice === 'delete').length
    if (!chosen.length) {
      return
    }
    $('#reviewRenames').text(`${chosen.length - deletes} to be renamed`)
    $('#reviewDeletes').text(deletes ? `${deletes} to be deleted for good` : '')
    Modal.getOrCreateInstance('#reviewConfirm').show()
  })

  $('#reviewConfirmed').on('click', submitMarks)

  window.addEventListener('storage', function (e) {
    if (e.key === marksKey) {
      marks = read(marksKey) || {}
      showMarks()
    }
  })

  load()
}
