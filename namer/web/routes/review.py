"""
Defines the routes of the review page.
"""

from pathlib import Path

from flask import Blueprint, Response, abort, jsonify, render_template, request, send_file

from namer.configuration import NamerConfig
from namer.web.actions import SearchType, get_phash_results, get_search_results
from namer.web.paths import resolve_failed_file
from namer.web.review import FailedList, assets_version, candidates, review_page, studio_of
from namer.web.stills import READY, WAITING, Stills


def get_routes(config: NamerConfig, stills: Stills) -> Blueprint:
    """
    Builds the review blueprint for flask with passed in context, the NamerConfig.
    """
    listing = FailedList(config)
    blueprint = Blueprint('review', __name__, url_prefix='/api')

    @blueprint.route('/v1/review', methods=['POST'])
    def review() -> Response:
        """One page of movies as HTML. Their pictures are taken from now on"""
        data = request.json or {}
        shown = review_page(
            config,
            listing,
            page=int(data.get('page') or 1),
            per_page=int(data.get('per_page') or 20),
            sort=data.get('sort') or 'match',
            query=data.get('query') or '',
            show=data.get('show') or 'all',
            marks=data.get('marks'),
            fresh=bool(data.get('fresh')),
        )

        files = [config.failed_dir.resolve() / movie['file'] for movie in shown.movies]
        stills.request(files)
        for movie, file in zip(shown.movies, files):
            movie['version'] = stills.key(file)

        return jsonify(
            {
                'html': render_template('render/reviewMovies.html', movies=shown.movies, stills=stills.count, config=config),
                'total': shown.total,
                'page': shown.page,
                'pages': shown.pages,
                'dropped': shown.dropped,
                'assets': assets_version(),
            }
        )

    @blueprint.route('/v1/review_search', methods=['POST'])
    def review_search() -> Response:
        """Scenes for one movie, by the name given or by its phash"""
        data = request.json or {}
        file = str(data.get('file') or '')
        resolve_failed_file(file, config)

        query = str(data.get('query') or '').strip()
        if data.get('phash'):
            res = get_phash_results(file, SearchType.ANY, config)
        elif query:
            res = get_search_results(query, SearchType.ANY, file, config)
        else:
            abort(400)

        files = res.get('files') or []
        duration = files[0].get('local_duration') if files else None
        return jsonify({'html': render_template('render/reviewCandidates.html', candidates=candidates(files, duration, file, studio_of(file, config))), 'assets': assets_version()})

    @blueprint.route('/v1/stills', methods=['POST'])
    def states() -> Response:
        """Which pictures of the movies are there"""
        res = {}
        for file in (request.json or {}).get('files') or []:
            path = _movie_or_none(str(file), config)
            res[file] = stills.states(path) if path else []
        return jsonify(res)

    @blueprint.route('/v1/still', methods=['GET'])
    def still() -> Response:
        state, picture = stills.get(resolve_failed_file(request.args.get('file', default='', type=str), config), request.args.get('number', default=-1, type=int))
        if state == WAITING:
            return Response(status=202)
        if state != READY or not picture:
            abort(404)
        # the page asks with the version of the movie: another movie has another address
        return send_file(picture, mimetype='image/jpeg', max_age=24 * 60 * 60)

    return blueprint


def _movie_or_none(file: str, config: NamerConfig) -> 'Path | None':
    """One that was renamed meanwhile must not take the answer for the others with it"""
    root = config.failed_dir.resolve()
    if not file or '\\' in file:
        return None
    try:
        path = (root / file).resolve()
        return path if path.is_relative_to(root) and path.is_file() else None
    except (OSError, RuntimeError, ValueError):
        return None
