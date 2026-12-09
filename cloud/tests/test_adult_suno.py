import io

import numpy as np
import pytest
import soundfile as sf
from fastapi import HTTPException

from server.adult_suno import approved_lan, recording_info


@pytest.mark.parametrize(("host", "allowed"), [
    ("10.1.2.3", True), ("172.20.10.2", True), ("192.168.0.9", True),
    ("0.0.0.0", False), ("127.0.0.1", False), ("1.1.1.1", False), ("::", False),
])
def test_trial_accepts_only_private_lan_bindings(host, allowed):
    assert approved_lan(host) is allowed


def test_recording_checks_actual_signal_and_pcm_shape():
    signal = np.sin(np.arange(32000) / 19) * 0.25
    wav = io.BytesIO()
    sf.write(wav, signal, 16000, format="WAV", subtype="PCM_16")
    report = recording_info(wav.getvalue())
    assert report["duration_s"] == 2 and report["rms"] > 0.1
    stereo = io.BytesIO()
    sf.write(stereo, np.column_stack((signal, signal)), 16000, format="WAV", subtype="PCM_16")
    with pytest.raises(HTTPException, match="16 kHz mono"):
        recording_info(stereo.getvalue())
