"""Authenticated local JSON requests, derived from pytapo 3.4.43 (MIT)."""
import asyncio

import requests

from .errors import (ProtocolError, SettingRejected, check_rpc, reject_redirect)
from .legacy import LegacyTransport
from .tpap import Tpap, discover_login, legacy_login_offered, rejects_legacy_login, tpap_from_discover


class Camera:
    def __init__(self, host, user, password, cloud_password=''):
        try:
            probe = requests.get(f'http://{host}:443', timeout=2, allow_redirects=False)
            reject_redirect(probe.status_code)
            self.klap = '200 OK' in probe.text
        except requests.RequestException:
            self.klap = False
        if self.klap:
            from .klap import Klap
            self.transport = Klap(host, 443, user, password)
        else:
            discovery = discover_login(host, 443)
            legacy = legacy_login_offered(discovery)
            if tpap_from_discover(discovery) is not None or (not legacy and rejects_legacy_login(host, 443)):
                self.transport = Tpap(host, 443, user, password, cloudPassword=cloud_password,
                                      discovery=discovery)
            else:
                self.transport = LegacyTransport(host, 443, user, password, retryStok=False)
                if legacy:
                    self.transport.isSecureConnectionCached = True
        self.loop = asyncio.new_event_loop()
        self.cache = {}
        try:
            self.loop.run_until_complete(self.transport.authenticate())
            if self.klap:
                self.basicInfo = self.call('get_device_info', None)
            else:
                self.basicInfo = self.call('getDeviceInfo', {'device_info': {'name': ['basic_info']}})
        except BaseException:
            self.close()
            raise

    def close(self):
        try:
            self.loop.run_until_complete(self.transport.close())
            self.loop.run_until_complete(self.loop.shutdown_asyncgens())
        finally:
            self.loop.close()

    def send(self, request, *, setting=False):
        try:
            response = self.loop.run_until_complete(self.transport.send(request))
        except SettingRejected:
            raise
        except (KeyError, TypeError, IndexError, ValueError):
            raise ProtocolError() from None
        check_rpc(response, setting=setting)
        return response

    def call(self, method, params):
        command = {'method': method}
        if params is not None:
            command['params'] = params
        # An ambiguous rejection of an individual optional RPC may mean that
        # setting is unreadable, even at the outer multipleRequest envelope.
        # Do not treat the initial device identity query as optional.
        reply = self.send({'method': 'multipleRequest', 'params': {'requests': [command]}},
                          setting=method not in ('getDeviceInfo', 'get_device_info'))
        try:
            result = reply['result']['responses'][0]
        except (KeyError, IndexError, TypeError):
            raise ProtocolError() from None
        check_rpc(result, setting=True)
        return result.get('result', result)

    def _audio(self, method, item):
        # Preserve both historic forms. Only an explicit setting rejection permits
        # a different envelope. A partial success is not permission to retry.
        full = ['speaker', 'microphone', 'record_audio']
        for nested in (True, False):
            for many in (False, True):
                alias = method if nested else (method, 'plain')
                if many and alias in self.cache:
                    return self.cache[alias]
                params = {'audio_config': {'name': full if many else [item]}}
                if nested:
                    params['method'] = 'get'
                try:
                    reply = self.call(method, params)
                except SettingRejected:
                    if many and not nested:
                        raise
                    continue
                if many:
                    self.cache[alias] = reply
                return reply

    def _alarm(self, method, section, item):
        try:
            return self.call('getAlertConfig', {section: {'name': [item, 'capability']}})
        except SettingRejected:
            try:
                return self.call('getAlertConfig', {section: {'name': [item]}})
            except SettingRejected:
                return self.call(method, {section: {'name': [item]}})

    def _detector(self, spec):
        # Only this camera's primary input. Never infer another lens from the
        # selected RTSP quality or an unrelated AI/tracking advertisement.
        section = spec.section
        params = {section: {'name': [spec.item]}}
        try:
            reply = self.call(spec.getter, params)
        except SettingRejected:
            params[section]['chn_id'] = [1]
            reply = self.call(spec.getter, params)
            block = reply[section]['detection_chn']['1']
            return {section: {spec.item: block}, 'channel': 1}
        return reply

    def read(self, spec):
        method, section, item = spec.getter, spec.section, spec.item
        key = (method, item) if section == 'audio_config' else method
        if key not in self.cache:
            try:
                if section == 'audio_config':
                    reply = self._audio(method, item)
                elif section == 'msg_alarm':
                    reply = self._alarm(method, section, item)
                elif section in ('pet_detection', 'vehicle_detection'):
                    reply = self._detector(spec)
                else:
                    reply = self.call(method, {section: {'name': 'common' if item == 'common' else [item]}})
                self.cache[key] = reply
            except SettingRejected as error:
                self.cache[key] = type(error)
                raise
        reply = self.cache[key]
        if isinstance(reply, type) and issubclass(reply, SettingRejected):
            raise reply()
        return reply[section][item]

    def night_modes(self):
        try:
            response = self.call('getNightVisionCapability', {'image_capability': {'name': ['supplement_lamp']}})
            modes = response['image_capability']['supplement_lamp']['night_vision_mode_range']
            return modes if isinstance(modes, list) else []
        except (SettingRejected, KeyError, TypeError):
            # Some cameras implement night vision without advertising writable modes.
            return []

    def write(self, spec, fields):
        params = {spec.section: {spec.item: fields}}
        if spec.section in ('pet_detection', 'vehicle_detection') and (
                self.cache.get(spec.getter, {}).get('channel') == 1):
            params = {spec.section: {'chn_id': [1], 'detection_chn': {'1': fields}}}
        # Firmware may couple detection, image and audio settings. Invalidate
        # all entries, including audio aliases, before writing and verifying.
        self.cache.clear()
        if spec.section == 'msg_alarm':
            # Preserve the device's alarm modes, type and light configuration.
            self.send({'method': 'set', **params}, setting=True)
        elif self.klap and spec.section == 'led':
            self.call('set_led_off', {'led_off': int(fields['enabled'] == 'off')})
        else:
            if spec.section == 'audio_config' and spec.item != 'record_audio':
                params['method'] = 'set'
            if spec.field == 'volume':
                params[spec.section][spec.item] = {'volume': int(fields['volume'])}
            self.call(spec.setter, params)
