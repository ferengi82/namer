// noinspection ES6UnusedImports
// eslint-disable-next-line no-unused-vars
import { Modal, Popover } from 'bootstrap'

import $ from 'jquery'
import 'datatables.net-bs5'
import 'datatables.net-colreorder-bs5'
import 'datatables.net-buttons/js/buttons.colVis'
import 'datatables.net-buttons-bs5'
import 'datatables.net-responsive'
import 'datatables.net-responsive-bs5'
import 'datatables.net-fixedheader'
import 'datatables.net-fixedheader-bs5'
import { escape } from 'lodash'

import { Helpers } from './helpers'
import './themes'
import './review'
import './log'

window.jQuery = $

const filesResult = $('#filesResult')
const tableButtons = $('#tableButtons')
const resultForm = $('#searchResults .modal-body')
const resultFormTitle = $('#modalSearchResultsLabel span')
const logForm = $('#logFile .modal-body')
const logFormTitle = $('#modalLogsLabel span')
const searchForm = $('#searchForm')
const searchButton = $('#searchForm .modal-footer .search')
const phashButton = $('#searchForm .modal-footer .phash')
const queryInput = $('#queryInput')
const queryType = $('#queryType')
const deleteFile = $('#deleteFile')
const queueSize = $('#queueSize')
const refreshFiles = $('#refreshFiles')
const deleteButton = $('#deleteButton')
const videoPlayer = $('#videoPlayer')
const videoPlayerClose = $('#videoPlayerClose')
const logFilePlayBtn = $('#logFilePlayBtn')
const searchResultsPlayBtn = $('#searchResultsPlayBtn')

let modalButton

searchButton.on('click', function () {
  resultForm.html(Helpers.getProgressBar())

  const data = {
    query: queryInput.val(),
    file: queryInput.data('file'),
    type: queryType.val()
  }

  const title = escape(`(${data.file}) [${data.query}]`)
  resultFormTitle.html(title)
  resultFormTitle.attr('title', title)
  showSearchResultsPlayBtn(data.file)

  Helpers.request('./api/v1/get_search', data, function (data) {
    Helpers.render('searchResults', data, resultForm, function (selector) {
      Helpers.initTooltips(selector)
    })
  }, function () {
    Helpers.showFailure(resultForm)
  })
})

phashButton.on('click', function () {
  resultForm.html(Helpers.getProgressBar())

  const data = {
    file: queryInput.data('file'),
    type: queryType.val()
  }

  const title = escape(`(${data.file})`)
  resultFormTitle.html(title)
  resultFormTitle.attr('title', title)
  showSearchResultsPlayBtn(data.file)

  Helpers.request('./api/v1/get_phash', data, function (data) {
    Helpers.render('searchResults', data, resultForm, function (selector) {
      Helpers.initTooltips(selector)
    })
  }, function () {
    Helpers.showFailure(resultForm)
  })
})

queryInput.on('keyup', function (e) {
  if (e.which === 13) {
    searchButton.click()
  }
})

filesResult.on('click', '.match', function () {
  modalButton = $(this)
  const query = modalButton.data('query')
  const file = modalButton.data('file')
  queryInput.val(query)
  queryInput.data('file', file)
})

filesResult.on('click', '.log', function () {
  logForm.html(Helpers.getProgressBar())
  modalButton = $(this)
  const data = {
    file: modalButton.data('file')
  }

  const title = escape(`[${data.file}]`)

  logFormTitle.html(title)
  logFormTitle.attr('title', title)
  showLogFilePlayBtn(data.file)

  Helpers.request('./api/v1/read_failed_log', data, function (data) {
    Helpers.render('logFile', data, logForm, function (selector) {
      Helpers.initTooltips(selector)
    })
  }, function () {
    Helpers.showFailure(logForm)
  })
})

$('#filesResult, #review').on('click', '.play', function () {
  const file = $(this).data('file')
  const name = $(this).data('name')
  openVideoPlayer(file, name)
})

logFilePlayBtn.on('click', function () {
  openVideoPlayer($(this).data('file'), $(this).data('file'))
})

searchResultsPlayBtn.on('click', function () {
  openVideoPlayer($(this).data('file'), $(this).data('file'))
})

videoPlayerClose.on('click', closeVideoPlayer)

// The player is a floating panel, not a modal: opening it leaves the log or search results open
function openVideoPlayer (file, name) {
  if (!file) {
    return
  }
  const videoEl = document.getElementById('videoPlayerEl')
  const errorEl = document.getElementById('videoPlayerError')
  const titleSpan = $('#modalVideoLabel span')
  titleSpan.text(name || file)
  titleSpan.attr('title', name || file)
  errorEl.classList.add('d-none')
  errorEl.textContent = ''
  videoPlayer.data('file', file)
  restorePlayerBox()
  videoPlayer.removeClass('d-none')
  keepPlayerInView()
  videoEl.onerror = function () {
    errorEl.textContent = 'Video konnte nicht geladen oder abgespielt werden.'
    errorEl.classList.remove('d-none')
  }
  const lacking = lackingCodecs(videoEl)
  const url = `./api/v1/stream?file=${encodeURIComponent(file)}${lacking.length ? `&reencode=${lacking.join(',')}` : ''}`
  videoEl.muted = true // each video starts without sound, the browser's controls switch it on
  videoEl.src = url
  videoEl.load()
  videoEl.play().catch(function () {}) // closed again or another one opened, errors are shown by onerror
  setupPlayerSeek(videoEl, url)
}

// Not every browser decodes these, hevc for one needs hardware support. It would play the sound to a black picture,
// without an error, so the server is asked to convert them.
const optionalCodecs = {
  hevc: ['video/mp4; codecs="hvc1.1.6.L93.B0"'],
  av1: ['video/mp4; codecs="av01.0.08M.08"'],
  vp9: ['video/mp4; codecs="vp09.00.10.08"', 'video/webm; codecs="vp9"']
}

function lackingCodecs (videoEl) {
  return Object.keys(optionalCodecs).filter(codec => !optionalCodecs[codec].some(type => videoEl.canPlayType(type)))
}

// What ffmpeg converts while it plays is a live stream, the browser's own controls can not seek in it. For those the
// server tells the duration, and seeking asks for the stream again from that second (t=).
let seekSetup = 0

function hidePlayerSeek () {
  seekSetup++
  document.getElementById('videoPlayerSeek').classList.add('d-none')
  const videoEl = document.getElementById('videoPlayerEl')
  videoEl.ontimeupdate = null
}

function setupPlayerSeek (videoEl, url) {
  hidePlayerSeek()
  const current = seekSetup
  fetch(url, { method: 'HEAD' }).then(function (response) {
    const duration = parseFloat(response.headers.get('X-Video-Duration'))
    // another video may have been opened, or the player closed, in the meantime
    if (current !== seekSetup || !response.ok || !(duration > 0)) {
      return
    }
    const bar = document.getElementById('videoPlayerSeekBar')
    const time = document.getElementById('videoPlayerSeekTime')
    let offset = 0
    let dragging = false
    const show = function (seconds) {
      time.textContent = `${formatSeconds(seconds)} / ${formatSeconds(duration)}`
    }
    const update = function () {
      if (!dragging) {
        const position = Math.min(offset + videoEl.currentTime, duration)
        bar.value = position
        show(position)
      }
    }
    bar.max = Math.floor(duration)
    bar.oninput = function () {
      dragging = true
      show(Number(bar.value))
    }
    bar.onchange = function () {
      dragging = false
      offset = Number(bar.value)
      videoEl.src = `${url}&t=${offset}`
      videoEl.load()
      videoEl.play().catch(function () {}) // not allowed to start by itself, or the next seek came first
    }
    videoEl.ontimeupdate = update
    update()
    document.getElementById('videoPlayerSeek').classList.remove('d-none')
  }).catch(function () {}) // no seek bar then, the video itself reports its errors
}

function formatSeconds (seconds) {
  const whole = Math.floor(seconds)
  return [Math.floor(whole / 3600), Math.floor(whole / 60) % 60, whole % 60].map(part => String(part).padStart(2, '0')).join(':')
}

function closeVideoPlayer () {
  rememberPlayerBox()
  videoPlayer.addClass('d-none')
  videoPlayer.removeData('file')
  const videoEl = document.getElementById('videoPlayerEl')
  if (videoEl) {
    hidePlayerSeek()
    videoEl.onerror = null
    videoEl.pause()
    videoEl.removeAttribute('src')
    videoEl.load()
  }
  const errorEl = document.getElementById('videoPlayerError')
  if (errorEl) {
    errorEl.classList.add('d-none')
    errorEl.textContent = ''
  }
}

// A renamed or deleted file is gone from the failed folder: stop playing it
function closeVideoPlayerFor (file) {
  if (file && videoPlayer.data('file') === file) {
    closeVideoPlayer()
  }
}

const playerBoxKey = 'namer.videoPlayer.box'

function rememberPlayerBox () {
  const el = videoPlayer[0]
  if (!el || videoPlayer.hasClass('d-none')) {
    return
  }
  const box = el.getBoundingClientRect()
  try {
    localStorage.setItem(playerBoxKey, JSON.stringify({ left: box.left, top: box.top, width: box.width, height: box.height }))
  } catch { // storage unavailable: the player opens at its default place
  }
}

function restorePlayerBox () {
  let box = null
  try {
    box = JSON.parse(localStorage.getItem(playerBoxKey))
  } catch { // storage unavailable: the player opens at its default place
  }
  if (!box) {
    return
  }
  const el = videoPlayer[0]
  el.style.width = `${box.width}px`
  el.style.height = `${box.height}px`
  placePlayer(box.left, box.top)
}

function placePlayer (left, top) {
  const el = videoPlayer[0]
  el.style.right = 'auto'
  el.style.bottom = 'auto'
  el.style.left = `${left}px`
  el.style.top = `${top}px`
}

// Never lose the header (the only handle) outside the window
function keepPlayerInView () {
  const el = videoPlayer[0]
  if (!el) {
    return
  }
  const box = el.getBoundingClientRect()
  const left = Math.min(Math.max(0, box.left), Math.max(0, window.innerWidth - Math.min(box.width, 120)))
  const top = Math.min(Math.max(0, box.top), Math.max(0, window.innerHeight - 40))
  if (left !== box.left || top !== box.top) {
    placePlayer(left, top)
  }
}

videoPlayer.find('.video-float-handle').on('pointerdown', function (e) {
  if (e.button !== 0 || $(e.target).closest('button').length) {
    return
  }
  const handle = this
  const box = videoPlayer[0].getBoundingClientRect()
  const dx = e.clientX - box.left
  const dy = e.clientY - box.top
  handle.setPointerCapture(e.pointerId)
  const move = function (ev) {
    placePlayer(ev.clientX - dx, ev.clientY - dy)
    keepPlayerInView()
  }
  const stop = function () {
    handle.removeEventListener('pointermove', move)
    handle.removeEventListener('pointerup', stop)
    handle.removeEventListener('pointercancel', stop)
    rememberPlayerBox()
  }
  handle.addEventListener('pointermove', move)
  handle.addEventListener('pointerup', stop)
  handle.addEventListener('pointercancel', stop)
  e.preventDefault()
})

// Resized at its corner: remember that too, once the resizing stops
if (videoPlayer.length && window.ResizeObserver) {
  let resized
  new ResizeObserver(function () {
    clearTimeout(resized)
    resized = setTimeout(rememberPlayerBox, 300)
  }).observe(videoPlayer[0])
}

$(window).on('resize', function () {
  if (!videoPlayer.hasClass('d-none')) {
    keepPlayerInView()
  }
})

function showLogFilePlayBtn (file) {
  if (!file) {
    logFilePlayBtn.addClass('d-none')
    return
  }
  logFilePlayBtn.data('file', file)
  logFilePlayBtn.removeClass('d-none')
}

function showSearchResultsPlayBtn (file) {
  if (!file) {
    searchResultsPlayBtn.addClass('d-none')
    return
  }
  searchResultsPlayBtn.data('file', file)
  searchResultsPlayBtn.removeClass('d-none')
}

filesResult.on('click', '.delete', function () {
  modalButton = $(this)
  const file = modalButton.data('file')
  deleteFile.val(file)
  deleteFile.data('file', file)
})

refreshFiles.on('click', function () {
  Helpers.refreshFiles(filesResult, tableButtons, $(this).data('target'))
  if (queueSize) {
    Helpers.updateQueueSize(queueSize)
  }
})

searchForm.on('shown.bs.modal', function () {
  queryInput.focus()
})

resultForm.on('click', '.rename', rename)
logForm.on('click', '.rename', rename)

deleteButton.on('click', function () {
  const data = {
    file: deleteFile.data('file')
  }

  takeFromList('./api/v1/delete', data, 'deleted')
})

function rename () {
  const data = {
    file: $(this).data('file'),
    scene_id: $(this).data('scene-id')
  }

  takeFromList('./api/v1/rename', data, 'renamed')
}

// The row goes only with its file: the server answers false if it could not move or delete it
function takeFromList (url, data, action) {
  const button = modalButton // another row may be opened before the answer is there
  const failed = function () {
    Helpers.showActionError(filesResult, `${data.file} could not be ${action}.`)
  }

  Helpers.hideActionError()
  Helpers.request(url, data, function (done) {
    if (!done) {
      failed()
      return
    }
    closeVideoPlayerFor(data.file)
    Helpers.removeRow(button)
  }, failed)
}

Helpers.setTableSort(filesResult, tableButtons)

if (queueSize) {
  Helpers.updateQueueSize(queueSize)
  setInterval(function () {
    Helpers.updateQueueSize(queueSize)
  }, 5000)
}
