"""
Defines the route of the log page.
"""

from flask import Blueprint, Response, jsonify, request

from namer.web.logs import RecentLog, recent_log


def get_routes(log: RecentLog = recent_log) -> Blueprint:
    """
    Builds the log blueprint for flask.
    """
    blueprint = Blueprint('log', __name__, url_prefix='/api')

    @blueprint.route('/v1/log', methods=['GET'])
    def entries() -> Response:
        """The messages after the last one the page has"""
        response = jsonify(log.after(request.args.get('after', 0, type=int), request.args.get('run', '')))
        response.headers['Cache-Control'] = 'no-store'
        return response

    return blueprint
