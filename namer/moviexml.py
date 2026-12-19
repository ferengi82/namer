"""
Reads movie.xml (your.movie.name.nfo) of Emby/Jellyfin format in to a LookedUpFileInfo,
allowing the metadata to be written in to video files (currently only mp4's),
or used in renaming the video file.
"""

import re
from pathlib import Path
from typing import Any, List, Optional
from xml.dom.minidom import Document, Element, parseString

from namer.command import set_permissions
from namer.comparison_results import LookedUpFileInfo, Performer
from namer.configuration import NamerConfig
from namer.videophash import PerceptualHash


# not allowed in xml, not even escaped: a single one makes the whole file unreadable
_NOT_IN_XML = re.compile('[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]')


def xml_text(text: Any) -> str:
    """
    Texts of ThePornDB are copied from web pages, control characters are among them now and then.
    """
    return _NOT_IN_XML.sub('', str(text))


def get_childnode(node: Element, name: str) -> Element:
    return node.getElementsByTagName(name)[0]


def get_all_childnode(node: Element, name: str) -> List[Element]:
    return node.getElementsByTagName(name)


def get_childnode_text(node: Element, name: str) -> Optional[str]:
    # namer itself writes empty elements (<outline/>, <phoenixadulturlid/>): they have no child
    return next(iter(get_all_childnode_text(node, name)), None)


def get_all_childnode_text(node: Element, name: str) -> List[str]:
    return [x.childNodes[0].data for x in node.getElementsByTagName(name) if x.childNodes]


def parse_movie_xml_file(xml_file: Path) -> LookedUpFileInfo:
    """
    Parse an Emby/Jellyfin xml file and creates a LookedUpFileInfo from the data.
    """
    # the file itself names its encoding, if that is not utf-8
    movie: Any = parseString(xml_file.read_bytes())
    info = LookedUpFileInfo()
    info.name = get_childnode_text(movie, 'title')
    info.site = get_childnode_text(movie, 'studio')
    info.date = get_childnode_text(movie, 'releasedate')
    info.description = get_childnode_text(movie, 'plot')
    art = get_all_childnode(movie, 'art')
    info.poster_url = get_childnode_text(art[0], 'poster') if art else None

    info.performers = []
    for actor in get_all_childnode(movie, 'actor'):
        name = get_childnode_text(actor, 'name')
        if actor and name:
            performer = Performer(name)
            performer.alias = get_childnode_text(actor, 'alias')
            performer.role = get_childnode_text(actor, 'role')
            info.performers.append(performer)

    phoenixadulturlid = get_childnode_text(movie, 'phoenixadulturlid')
    if phoenixadulturlid:
        info.look_up_site_id = phoenixadulturlid

    theporndbid = get_childnode_text(movie, 'theporndbid')
    if theporndbid:
        info.uuid = theporndbid

    info.source_url = get_childnode_text(movie, 'sourceid')

    # written as tags if enable_metadataapi_genres is off, the only genre is default_genre then
    info.tags = get_all_childnode_text(movie, 'tag') or get_all_childnode_text(movie, 'genre')

    info.original_parsed_filename = None
    info.original_query = None
    info.original_response = None

    return info


def add_sub_element(doc: Document, parent: Element, name: str, text: Optional[str] = None) -> Element:
    sub_element = doc.createElement(name)
    parent.appendChild(sub_element)

    if text:
        txt_node = doc.createTextNode(xml_text(text))
        sub_element.appendChild(txt_node)

    return sub_element


def add_all_sub_element(doc: Document, parent: Element, name: str, text_list: List[str]) -> None:
    if text_list:
        for text in text_list:
            sub_element = doc.createElement(name)
            parent.appendChild(sub_element)
            txt_node = doc.createTextNode(xml_text(text))
            sub_element.appendChild(txt_node)


def write_movie_xml_file(info: LookedUpFileInfo, config: NamerConfig, trailer: Optional[Path] = None, poster: Optional[Path] = None, background: Optional[Path] = None, phash: Optional[PerceptualHash] = None) -> str:
    """
    Parse porndb info and create an Emby/Jellyfin xml file from the data.
    """
    doc = Document()
    root: Element = doc.createElement('movie')
    doc.appendChild(root)
    add_sub_element(doc, root, 'plot', info.description)
    add_sub_element(doc, root, 'outline')
    add_sub_element(doc, root, 'title', info.name)
    add_sub_element(doc, root, 'dateadded')
    add_sub_element(doc, root, 'trailer', str(trailer) if trailer else info.trailer_url)
    add_sub_element(doc, root, 'year', info.date[:4] if info.date else None)
    add_sub_element(doc, root, 'premiered', info.date)
    add_sub_element(doc, root, 'releasedate', info.date)
    add_sub_element(doc, root, 'mpaa', 'XXX')

    art = add_sub_element(doc, root, 'art')
    add_sub_element(doc, art, 'poster', poster.name if poster else info.poster_url)
    add_sub_element(doc, art, 'background', background.name if background else info.background_url)

    if config.enable_metadataapi_genres:
        add_all_sub_element(doc, root, 'genre', info.tags)
    else:
        add_all_sub_element(doc, root, 'tag', info.tags)
        add_sub_element(doc, root, 'genre', config.default_genre)

    add_sub_element(doc, root, 'studio', info.site)
    add_sub_element(doc, root, 'theporndbid', str(info.uuid) if info.uuid else None)
    add_sub_element(doc, root, 'theporndbguid', str(info.guid) if info.guid else None)
    add_sub_element(doc, root, 'phoenixadultid')
    add_sub_element(doc, root, 'phoenixadulturlid')

    add_sub_element(doc, root, 'phash', str(phash.phash) if phash else None)
    add_sub_element(doc, root, 'sourceid', info.source_url)

    for performer in info.performers:
        actor = add_sub_element(doc, root, 'actor')
        add_sub_element(doc, actor, 'type', 'Actor')
        add_sub_element(doc, actor, 'name', f'{performer.name} ({performer.disambiguation})' if config.use_disambiguation and performer.disambiguation else performer.name)
        add_sub_element(doc, actor, 'alias', performer.alias)
        add_sub_element(doc, actor, 'role', performer.role)

        if performer.image:
            image = performer.image.name if isinstance(performer.image, Path) else performer.image
            add_sub_element(doc, actor, 'image', image)

        add_sub_element(doc, actor, 'thumb')

    add_sub_element(doc, root, 'fileinfo')

    return str(doc.toprettyxml(indent='  ', newl='\n', encoding='UTF-8'), encoding='UTF-8')


def write_nfo(video_file: Path, new_metadata: LookedUpFileInfo, namer_config: NamerConfig, trailer: Optional[Path], poster: Optional[Path], background: Optional[Path], phash: Optional[PerceptualHash]):
    """
    Writes an .nfo to the correct place for a video file.
    """
    if video_file and new_metadata and namer_config.write_nfo:
        target = video_file.parent / (video_file.stem + '.nfo')
        with open(target, 'wt', encoding='UTF-8') as nfo_file:
            data = write_movie_xml_file(new_metadata, namer_config, trailer, poster, background, phash)
            nfo_file.write(data)

        set_permissions(target, namer_config)
