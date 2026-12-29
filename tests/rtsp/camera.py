"""Loopback RTSP only. Run using Ubuntu's /usr/bin/python3."""
import os
import sys
import gi
gi.require_version("Gst", "1.0")
gi.require_version("GstRtspServer", "1.0")
from gi.repository import Gst, GstRtspServer, GLib

Gst.init(None)
server = GstRtspServer.RTSPServer.new()
server.set_address("127.0.0.1")
server.set_service(sys.argv[1])
factory = GstRtspServer.RTSPMediaFactory.new()
factory.set_shared(True)
if os.getenv('RTSP_TEST_STABLE_CLOCK') == '1':
    class TimingMedia(GstRtspServer.RTSPMedia):
        def do_setup_rtpbin(self, rtpbin):
            # Keep RTCP sender reports on the synthetic media clock even
            # when a VM corrects its wall clock during the delivery hold.
            rtpbin.set_property('ntp-time-source', 'running-time')
            return rtpbin.get_property('ntp-time-source').value_nick == 'running-time'

    factory.set_media_gtype(TimingMedia.__gtype__)
factory.set_launch("""( videotestsrc name=numbered is-live=true pattern=ball !
    video/x-raw,width=640,height=360,framerate=15/1,format=I420 !
    x264enc tune=zerolatency speed-preset=ultrafast bitrate=600 key-int-max=15 !
    rtph264pay name=pay0 pt=96 config-interval=1
    audiotestsrc is-live=true volume=0.03 ! audioconvert ! audioresample !
    audio/x-raw,rate=8000,channels=1 ! alawenc ! rtppcmapay name=pay1 pt=8 )""")
if os.getenv('RTSP_TEST_SILENT') == '1':
    factory.set_launch(factory.get_launch().split('audiotestsrc', 1)[0] + ')')
elif os.getenv('RTSP_TEST_AAC') == '1':
    factory.set_launch(factory.get_launch().replace(
        'audio/x-raw,rate=8000,channels=1 ! alawenc ! rtppcmapay',
        'audio/x-raw,rate=16000,channels=1 ! voaacenc ! rtpmp4gpay'))


def drop_frames(factory, media):
    # Drop exactly 15 input frames before encoding. Keep the RTP and audio clocks running.
    pad = media.get_element().get_by_name('numbered').get_static_pad('src')
    def select(pad, info):
        number = info.get_buffer().offset
        return Gst.PadProbeReturn.DROP if 105 <= number < 120 else Gst.PadProbeReturn.OK
    pad.add_probe(Gst.PadProbeType.BUFFER, select)


if os.getenv('RTSP_TEST_DROP') == '1':
    factory.connect('media-configure', drop_frames)
server.get_mount_points().add_factory("/stream1", factory)
secondary = GstRtspServer.RTSPMediaFactory.new()
secondary.set_shared(True)
secondary.set_launch(factory.get_launch().replace("640,height=360", "320,height=180"))
server.get_mount_points().add_factory("/stream2", secondary)
if not server.attach(None):
    raise SystemExit("RTSP port 18554 unavailable")
print(server.get_bound_port(), flush=True)
GLib.MainLoop().run()
