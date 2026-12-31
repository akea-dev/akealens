"""Allowed settings for directly connected Tapo cameras. No client-selected RPCs."""
from typing import NamedTuple


class Spec(NamedTuple):
    getter: str
    setter: str
    section: str
    item: str
    field: str
    options: tuple


TOGGLE = ('off', 'on')
VOLUME = tuple(str(i) for i in range(101))
LEVELS = tuple(str(i) for i in range(10, 101, 10))
BABY_LEVELS = ('low', 'medium', 'high')
DETECTORS = {
    'motion': Spec('getDetectionConfig', 'setDetectionConfig', 'motion_detection', 'motion_det', 'digital_sensitivity', LEVELS),
    'person': Spec('getPersonDetectionConfig', 'setPersonDetectionConfig', 'people_detection', 'detection', 'sensitivity', LEVELS),
    'pet': Spec('getPetDetectionConfig', 'setPetDetectionConfig', 'pet_detection', 'detection', 'sensitivity', LEVELS),
    'vehicle': Spec('getVehicleDetectionConfig', 'setVehicleDetectionConfig', 'vehicle_detection', 'detection', 'sensitivity', LEVELS),
    'baby': Spec('getBCDConfig', 'setBCDConfig', 'sound_detection', 'bcd', 'sensitivity', BABY_LEVELS),
}
CONTROLS = {
    'tracking': Spec('getTargetTrackConfig', 'setTargetTrackConfig', 'target_track', 'target_track_info', 'enabled', TOGGLE),
    'mic_volume': Spec('getAudioConfig', 'setMicrophoneVolume', 'audio_config', 'microphone', 'volume', VOLUME),
    'mic_mute': Spec('getAudioConfig', 'setMicrophoneVolume', 'audio_config', 'microphone', 'mute', TOGGLE),
    'mic_noise': Spec('getAudioConfig', 'setMicrophoneVolume', 'audio_config', 'microphone', 'noise_cancelling', TOGGLE),
    'speaker_volume': Spec('getAudioConfig', 'setSpeakerVolume', 'audio_config', 'speaker', 'volume', VOLUME),
    'record_audio': Spec('getAudioConfig', 'setRecordAudio', 'audio_config', 'record_audio', 'enabled', TOGGLE),
    'push': Spec('getMsgPushConfig', 'setMsgPushConfig', 'msg_push', 'chn1_msg_push_info', 'notification_enabled', TOGGLE),
    'push_rich': Spec('getMsgPushConfig', 'setMsgPushConfig', 'msg_push', 'chn1_msg_push_info', 'rich_notification_enabled', TOGGLE),
    'alarm': Spec('getLastAlarmInfo', '', 'msg_alarm', 'chn1_msg_alarm_info', 'enabled', TOGGLE),
    'led': Spec('getLedStatus', 'setLedStatus', 'led', 'config', 'enabled', TOGGLE),
    'day_night': Spec('getLightFrequencyInfo', 'setDayNightModeConfig', 'image', 'common', 'inf_type', ('auto', 'off', 'on')),
    'night_vision': Spec('getNightVisionModeConfig', 'setNightVisionModeConfig', 'image', 'switch', 'night_vision_mode', ('inf_night_vision', 'wtl_night_vision', 'md_night_vision')),
    'flip': Spec('getLdc', 'setLdc', 'image', 'switch', 'flip_type', ('off', 'center')),
    'white_light': Spec('getLdc', 'setLdc', 'image', 'switch', 'force_wtl_state', TOGGLE),
}
