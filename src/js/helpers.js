import $ from 'jquery'
import { Tooltip } from 'bootstrap'
import DataTable from "datatables.net"

export class Helpers {
  static #table
  static #queueSize = '0'

  static getProgressBar () {
    return '<div class="progress"><div id="progressBar" class="progress-bar progress-bar-striped progress-bar-animated" role="progressbar" aria-valuenow="0" aria-valuemin="0" aria-valuemax="100"></div></div>'
  }

  static refreshFiles (selector, tableButtons, target = 'files') {
    selector.html(Helpers.getProgressBar())

    let url
    switch (target) {
      case 'queue':
        url = 'get_queued'
        break
      default:
        url = 'get_files'
    }

    Helpers.request(`./api/v1/${url}`, null, function (data) {
      Helpers.render('failedFiles', data, selector, function (selector) {
        Helpers.setTableSort(selector, tableButtons)
      })
    }, function () {
      Helpers.showFailure(selector)
    })
  }

  static removeRow (selector, paging = false) {
    Helpers.#table
      .row(selector.parents('tr'))
      .remove()
      .draw(paging)
  }

  static setTableSort (selector, tableButtons) {
    const table = $(selector).children('table')
    Helpers.#table = new DataTable(table, {
      stateSave: true,
      stateSaveCallback: function (settings, data) {
        localStorage.setItem('DataTables_' + settings.sInstance, JSON.stringify(data))
      },
      stateLoadCallback: function (settings) {
        return JSON.parse(localStorage.getItem('DataTables_' + settings.sInstance))
      },
      responsive: true,
      autoWidth: false, // measures every cell: 0.6 s of 2.6 s for 2,500 files, the columns have their widths from the classes
      fixedHeader: true,
      colReorder: {
        fixedColumnsRight: 1
      },
      buttons: [
        {
          extend: 'colvis',
          columns: ':not(.noVis)',
          text: '<i class="bi bi-table"></i>',
          titleAttr: 'Column Visibility'
        }
      ]
    })

    // whatever the saved state says
    Helpers.#table.columns('.startHidden').visible(false)

    table.removeClass('loading') // only the rows of the first page are left, see main.scss
    tableButtons.empty()
    Helpers.#table.buttons().container().appendTo(tableButtons)
  }

  static render (template, res, selector, afterRender = null) {
    const data = {
      template,
      data: res,
      url: new URL(window.document.URL).pathname
    }

    Helpers.request('./api/v1/render', data, function (data) {
      selector.html(data.response)
      afterRender?.(selector)
    }, function () {
      Helpers.showFailure(selector)
    })
  }

  // Takes the place of the progress bar, which would stay forever
  static showFailure (selector) {
    selector.html($('<div class="alert alert-danger m-2" role="alert"></div>').text('The request failed, the log of namer tells why.'))
  }

  // Above the list, the dialog the action was started from is closed already
  static showActionError (selector, text) {
    Helpers.hideActionError()
    const close = $('<button type="button" class="btn-close" aria-label="Close"></button>').on('click', Helpers.hideActionError)
    $('<div id="actionError" class="alert alert-danger alert-dismissible m-2" role="alert"></div>').text(text).append(close).insertBefore(selector)
  }

  static hideActionError () {
    $('#actionError').remove()
  }

  static request (url, data, success = null, error = null) {
    const progressBar = $('#progressBar')

    $.ajax({
      xhr: function () {
        const xhr = new window.XMLHttpRequest()
        xhr.addEventListener('progress', function (evt) {
          if (evt.lengthComputable) {
            const percentComplete = Math.ceil(evt.loaded / evt.total * 100)
            if (progressBar) {
              progressBar.width(percentComplete + '%')
            }
          }
        }, false)

        return xhr
      },
      url,
      type: 'POST',
      data: JSON.stringify(data, null, 0),
      contentType: 'application/json',
      dataType: 'json',
      success,
      error
    })
  }

  static initTooltips (selector) {
    const tooltips = selector.find('[data-bs-toggle="tooltip"]')
    tooltips.each(function (index, element) {
      new Tooltip(element, {
        boundary: selector[0]
      })
    })
  }

  static updateQueueSize (selector) {
    Helpers.request('./api/v1/get_queue', null, function (data) {
      if (Helpers.#queueSize !== data) {
        Helpers.#queueSize = data
        selector.html(data)
      }
    })
  }
}
