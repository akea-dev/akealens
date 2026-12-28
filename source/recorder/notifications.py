"""Normalize ONVIF wire values before applying camera or recording policy."""
import re
from xml.etree import ElementTree


def check_declarations(reply):
    if re.search(r'<!\s*(DOCTYPE|ENTITY)', reply, re.I):
        raise ValueError('ONVIF document type is not supported')


def notification_items(reply):
    """Decode bounded wire facts without applying recording configuration."""
    check_declarations(reply)
    try:
        root = ElementTree.fromstring(reply)
    except ElementTree.ParseError as err:
        # Some devices omit namespace declarations on otherwise usable messages.
        notes = re.findall(r"<[^>]*NotificationMessage[^>]*>.*?</[^>]*NotificationMessage>", reply, re.S)
        if not notes:
            raise ValueError('invalid ONVIF XML') from err
        for note in notes:
            topic = re.search(r"<(?:[\w.-]+:)?Topic(?:\s[^>]*)?>([^<]*)<", note)
            # Match complete quoted attributes so their contents cannot be
            # mistaken for a property name or operation.
            tag_attrs = r"""((?:[^>'"]|"[^"]*"|'[^']*')*)"""
            attr = r"""([\w.:-]+)\s*=\s*(['"])(.*?)\2"""
            operation = ''
            for message in re.findall(r"<(?:[\w.-]+:)?Message\b" + tag_attrs + ">", note, re.S):
                fields = {key: value for key, _, value in re.findall(attr, message, re.S)}
                if 'PropertyOperation' in fields:
                    operation = fields['PropertyOperation']
            for attributes in re.findall(r"<(?:[\w.-]+:)?SimpleItem\b" + tag_attrs + ">", note, re.S):
                fields = {key: value for key, _, value in re.findall(attr, attributes, re.S)}
                if 'Name' in fields and 'Value' in fields:
                    item = notification_item(fields['Name'], fields['Value'], topic[1] if topic else '', operation)
                    if item:
                        yield item
        return

    def tag(node):
        return node.tag.rsplit('}', 1)[-1]

    for note in root.iter():
        if tag(note) != 'NotificationMessage':
            continue
        topic = next((child.text or '' for child in note if tag(child) == 'Topic'), '')
        message = next((node for node in note.iter() if tag(node) == 'Message' and
                        ('PropertyOperation' in node.attrib or any(tag(child) == 'Data' for child in node))), note)
        data = [node for node in message.iter() if tag(node) == 'Data']
        for node in (item for parent in (data or [message]) for item in parent.iter()):
            if tag(node) == 'SimpleItem':
                item = notification_item(node.get('Name', ''), node.get('Value', ''), topic,
                                         message.get('PropertyOperation', ''))
                if item:
                    yield item


def notification_item(name, raw_value, topic, operation):
    name = name.lower()
    if not re.fullmatch(r'[a-z0-9_.-]{1,64}', name):
        return ('__parse_error__', None, '', '')
    value = raw_value.lower()
    state = value in ('1', 'true') if value in ('0', '1', 'false', 'true') else None
    topic = topic.strip()
    if not re.fullmatch(r'[a-zA-Z0-9_:./-]{1,128}', topic):
        topic = ''
    return name, state, topic, operation.lower()[:24]
