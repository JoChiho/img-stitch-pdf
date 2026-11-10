# -*- coding: utf-8 -*-
"""video_upscale：分辨率/分段规划、命令构建、续跑判定与工具定位。"""

from __future__ import annotations

from pathlib import Path

import pytest

import video_upscale as vu


# ------------------------------------------------------------------ resolution / scale


def test_compute_output_size_720p_to_2k():
    w, h, scale = vu.compute_output_size(1280, 720, "2K")
    assert (w, h, scale) == (2560, 1440, 2.0)


def test_compute_output_size_720p_to_1080p_and_4k():
    w, h, scale = vu.compute_output_size(1280, 720, "1080p")
    assert (w, h) == (1920, 1080)
    assert scale == pytest.approx(1.5)
    w, h, scale = vu.compute_output_size(1280, 720, "4K")
    assert (w, h) == (3840, 2160)
    assert scale == pytest.approx(3.0)


def test_compute_output_size_preserves_aspect_and_even():
    w, h, scale = vu.compute_output_size(1280, 800, "2K")
    assert h == 1440
    assert w % 2 == 0 and h % 2 == 0
    assert abs(w / h - 1280 / 800) < 0.01


def test_compute_output_size_rejects_invalid():
    with pytest.raises(ValueError):
        vu.compute_output_size(0, 720, "2K")


def test_normalize_target_aliases():
    assert vu.normalize_target("1440p") == "2K"
    assert vu.normalize_target("2k") == "2K"
    assert vu.normalize_target("2160p") == "4K"
    assert vu.normalize_target(None) == "2K"


def test_even_dim():
    assert vu.even_dim(1) == 2
    assert vu.even_dim(2) == 2
    assert vu.even_dim(3) == 4
    assert vu.even_dim(1440) == 1440


def test_choose_inference_scale():
    # x4-only models always 4, even when target is 2x
    assert vu.choose_inference_scale("realesr-general-x4v3", 2.0) == 4
    assert vu.choose_inference_scale("realesrgan-x4plus", 1.5) == 4
    # anime: smallest native scale that covers the need
    assert vu.choose_inference_scale("realesr-animevideov3", 2.0) == 2
    assert vu.choose_inference_scale("realesr-animevideov3", 2.4) == 3
    assert vu.choose_inference_scale("realesr-animevideov3", 3.5) == 4
    assert vu.choose_inference_scale("realesr-animevideov3", 8.0) == 4


def test_output_path_beside_source_and_custom_dir(tmp_path: Path):
    src = tmp_path / "clip.mp4"
    assert vu.output_path(src, "2K") == tmp_path / "clip_2K.mp4"
    assert vu.output_path(src, "1080p") == tmp_path / "clip_1080p.mp4"
    other = tmp_path / "out"
    assert vu.output_path(src, "4K", other) == other / "clip_4K.mp4"


def test_work_dir_for(tmp_path: Path):
    src = tmp_path / "a.mp4"
    assert vu.work_dir_for(src).name == ".upscale_work_a"
    dest = tmp_path / "outs"
    assert vu.work_dir_for(src, dest) == dest / ".upscale_work_a"


# ------------------------------------------------------------------ segments


def test_plan_segments_even_split():
    segs = vu.plan_segments(20, 10)
    assert [(s.index, s.start, s.duration) for s in segs] == [
        (0, 0.0, 10.0),
        (1, 10.0, 10.0),
    ]
    assert segs[0].filename() == "seg_0000.mp4"


def test_plan_segments_merges_tiny_tail():
    segs = vu.plan_segments(10.05, 10)
    assert len(segs) == 1
    assert segs[0].start == 0.0
    assert segs[0].duration == pytest.approx(10.05)


def test_plan_segments_remainder():
    segs = vu.plan_segments(25, 10)
    assert len(segs) == 3
    assert segs[-1].start == pytest.approx(20.0)
    assert segs[-1].duration == pytest.approx(5.0)


def test_plan_segments_empty_or_invalid():
    assert vu.plan_segments(0, 10) == []
    assert vu.plan_segments(10, 0) == []
    assert vu.plan_segments(-1, 8) == []


def test_segment_duration_ok_tolerance():
    assert vu.segment_duration_ok(10.05, 10.0)
    assert vu.segment_duration_ok(9.8, 10.0)
    assert not vu.segment_duration_ok(8.0, 10.0)
    assert not vu.segment_duration_ok(None, 10.0)
    assert not vu.segment_duration_ok(0, 10.0)
    # relative tolerance for longer clips
    assert vu.segment_duration_ok(19.0, 20.0, abs_tol=0.25, rel_tol=0.1)


def test_resume_skips_complete_segments(tmp_path: Path):
    """Resume detection is: file exists + probed duration close to planned."""
    work = tmp_path / "work"
    work.mkdir()
    segs = vu.plan_segments(16, 8)
    durations = {segs[0].filename(): 8.02, segs[1].filename(): 3.0}

    def fake_probe(_ffprobe, path, run=None):
        name = Path(path).name
        if name in durations and (work / name).exists():
            return durations[name]
        return None

    (work / segs[0].filename()).write_bytes(b"fake")
    (work / segs[1].filename()).write_bytes(b"fake-short")
    skip = []
    redo = []
    for seg in segs:
        p = work / seg.filename()
        actual = fake_probe("ffprobe", p)
        if vu.segment_duration_ok(actual, seg.duration):
            skip.append(seg.index)
        else:
            redo.append(seg.index)
    assert skip == [0]
    assert redo == [1]


# ------------------------------------------------------------------ denoise / commands


def test_resolve_denoise_with_and_without_dn_flag():
    model, blend, alpha, flag = vu.resolve_denoise("realesr-general-x4v3", 0.0, supports_dn=True)
    assert model == "realesr-general-x4v3" and blend is None and flag == 0.0

    model, blend, alpha, flag = vu.resolve_denoise("realesr-general-x4v3", 1.0, supports_dn=False)
    assert model == vu.WDN_MODEL and blend is None and flag is None

    model, blend, alpha, flag = vu.resolve_denoise("realesr-general-x4v3", 0.3, supports_dn=True)
    assert model == "realesr-general-x4v3" and blend is None and flag == pytest.approx(0.3)

    model, blend, alpha, flag = vu.resolve_denoise("realesr-general-x4v3", 0.3, supports_dn=False)
    assert model == "realesr-general-x4v3"
    assert blend == vu.WDN_MODEL
    assert alpha == pytest.approx(0.3)
    assert flag is None

    # anime / x4plus have no denoise
    model, blend, alpha, flag = vu.resolve_denoise("realesrgan-x4plus", 0.5, supports_dn=True)
    assert model == "realesrgan-x4plus" and blend is None and flag is None


def test_build_upscale_command_includes_dn_only_when_supported(tmp_path: Path):
    exe = tmp_path / "realesrgan-ncnn-vulkan.exe"
    models = tmp_path / "models"
    cmd = vu.build_upscale_command(
        exe, tmp_path / "in", tmp_path / "out", model="realesr-general-x4v3",
        scale=4, models_dir=models, denoise=0.3, supports_dn=True,
    )
    assert cmd[0] == str(exe)
    assert cmd[cmd.index("-n") + 1] == "realesr-general-x4v3"
    assert cmd[cmd.index("-s") + 1] == "4"
    assert cmd[cmd.index("-m") + 1] == str(models)
    assert "-dn" in cmd and cmd[cmd.index("-dn") + 1] == "0.30"
    assert "-v" in cmd

    cmd2 = vu.build_upscale_command(
        exe, tmp_path / "in", tmp_path / "out", denoise=0.3, supports_dn=False
    )
    assert "-dn" not in cmd2


def test_build_upscale_command_rejects_empty_exe(tmp_path: Path):
    with pytest.raises(ValueError):
        vu.build_upscale_command("", tmp_path, tmp_path)


def test_build_extract_command_uses_output_seek():
    cmd = vu.build_extract_command("ffmpeg", "in.mp4", 8.0, 8.0, "frames/%08d.jpg")
    # -ss after -i for accurate cuts
    i = cmd.index("-i")
    ss = cmd.index("-ss")
    t = cmd.index("-t")
    assert i < ss < t
    assert cmd[ss + 1] == "8.000000"
    assert cmd[t + 1] == "8.000000"
    assert "-q:v" in cmd


def test_build_encode_command_nvenc_and_x264(tmp_path: Path):
    dest = tmp_path / "seg.mp4"
    nv = vu.build_encode_command(
        "ffmpeg", "out/%08d.jpg", "30", 2560, 1440, dest, "hevc_nvenc"
    )
    assert "-c:v" in nv and nv[nv.index("-c:v") + 1] == "hevc_nvenc"
    assert "-cq" in nv
    assert any("scale=2560:1440" in a for a in nv)
    assert any("format=yuv420p" in a for a in nv)
    assert nv[nv.index("-pix_fmt") + 1] == "yuv420p"
    assert nv[nv.index("-tag:v") + 1] == "hvc1"
    assert "-movflags" in nv and nv[nv.index("-movflags") + 1] == "+faststart"
    assert nv[-1] == str(dest)
    h264 = vu.build_encode_command(
        "ffmpeg", "out/%08d.jpg", "30", 2560, 1440, dest, "h264_nvenc"
    )
    assert h264[h264.index("-c:v") + 1] == "h264_nvenc"
    assert h264[h264.index("-profile:v") + 1] == "high"
    assert h264[h264.index("-level") + 1] == "5.1"
    assert h264[h264.index("-tag:v") + 1] == "avc1"
    assert h264[h264.index("-pix_fmt") + 1] == "yuv420p"
    assert any("format=yuv420p" in a for a in h264)
    assert any("out_range=tv" in a for a in h264)
    assert h264[h264.index("-movflags") + 1] == "+faststart"
    x = vu.build_encode_command(
        "ffmpeg", "out/%08d.jpg", "30000/1001", 1920, 1080, dest, "libx264"
    )
    assert x[x.index("-c:v") + 1] == "libx264"
    assert "-crf" in x
    assert x[x.index("-r") + 1] == "30000/1001"
    assert x[x.index("-pix_fmt") + 1] == "yuv420p"
    assert x[x.index("-profile:v") + 1] == "high"
    assert x[x.index("-level") + 1] == "5.1"
    assert any("format=yuv420p" in a for a in x)
    assert x[x.index("-movflags") + 1] == "+faststart"
    assert x[x.index("-tag:v") + 1] == "avc1"


def test_build_concat_and_mux(tmp_path: Path):
    segs = [tmp_path / "seg_0000.mp4", tmp_path / "seg_0001.mp4"]
    lst = vu.build_concat_list(segs, tmp_path / "concat.txt")
    text = lst.read_text(encoding="utf-8")
    assert "file 'seg_0000.mp4'" in text
    assert "file 'seg_0001.mp4'" in text

    mux = vu.build_mux_command(
        "ffmpeg",
        lst,
        "src.mp4",
        "out.mp4",
        has_audio=True,
        audio_codec="aac",
        duration=16.0,
        encoder="hevc_nvenc",
    )
    assert mux[mux.index("-f") + 1] == "concat"
    assert "-map" in mux and "1:a:0" in mux
    assert mux[mux.index("-c:a") + 1] == "copy"
    assert "-t" in mux
    assert mux[mux.index("-tag:v") + 1] == "hvc1"
    assert mux[mux.index("-movflags") + 1] == "+faststart"

    mux2 = vu.build_mux_command(
        "ffmpeg", lst, "src.mp4", "out.mp4", has_audio=True, audio_codec="pcm_blurry"
    )
    # unknown codec → aac transcode
    assert mux2[mux2.index("-c:a") + 1] == "aac"
    assert mux2[mux2.index("-movflags") + 1] == "+faststart"
    assert mux2[mux2.index("-tag:v") + 1] == "avc1"

    mux3 = vu.build_mux_command(
        "ffmpeg", lst, "src.mp4", "out.mp4", has_audio=False, encoder="libx264"
    )
    assert "1:a:0" not in mux3
    assert mux3[mux3.index("-movflags") + 1] == "+faststart"
    assert mux3[mux3.index("-tag:v") + 1] == "avc1"


def test_build_blend_command_expression():
    cmd = vu.build_blend_command("ffmpeg", "a.jpg", "b.jpg", "o.jpg", 0.3)
    assert any("A*(0.700000)+B*0.300000" in a for a in cmd)


# ------------------------------------------------------------------ parse helpers


def test_parse_frame_rate():
    s, fps = vu.parse_frame_rate("30000/1001")
    assert s == "30000/1001"
    assert fps == pytest.approx(30000 / 1001)
    assert vu.parse_frame_rate("30") == ("30", 30.0)
    assert vu.parse_frame_rate("0/1") == ("30", 30.0)
    assert vu.parse_frame_rate(None)[1] == 30.0


def test_parse_realesrgan_progress():
    assert vu.parse_realesrgan_progress("25.00%") == pytest.approx(25.0)
    assert vu.parse_realesrgan_progress("foo  9.5% bar") == pytest.approx(9.5)
    assert vu.parse_realesrgan_progress("nope") is None
    assert vu.parse_realesrgan_progress("120%") is None


def test_parse_ffmpeg_stats():
    info = vu.parse_ffmpeg_stats("frame=  120 fps= 31.5 q=18.0 size=    1024kB time=00:00:04.00 bitrate= 2000.0kbits/s speed=1.05x")
    assert info is not None
    assert info["frame"] == 120
    assert info["fps"] == pytest.approx(31.5)
    assert info["speed"] == "1.05x"
    assert vu.parse_ffmpeg_stats("hello") is None


def test_format_eta_and_progress():
    assert vu.format_eta(65) == "1:05"
    assert vu.format_eta(3661) == "1:01:01"
    assert vu.format_eta(None) == "--"
    text = vu.format_progress({"percent": 40, "segment": "分段 1/2 放大", "eta": "1:00"})
    assert "40.0%" in text and "分段 1/2" in text and "剩余 1:00" in text


def test_parse_ffprobe_json_video_and_audio():
    data = {
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "h264",
                "width": 1280,
                "height": 720,
                "r_frame_rate": "30/1",
                "avg_frame_rate": "30/1",
                "duration": "5.000000",
                "nb_frames": "150",
            },
            {"codec_type": "audio", "codec_name": "aac"},
        ],
        "format": {"duration": "5.000000"},
    }
    info = vu.parse_ffprobe_json(data, "clip.mp4")
    assert info.width == 1280 and info.height == 720
    assert info.fps == 30 and info.duration == 5.0
    assert info.has_audio and info.audio_codec == "aac"
    assert info.nb_frames == 150


def test_parse_ffprobe_json_no_video():
    with pytest.raises(ValueError):
        vu.parse_ffprobe_json({"streams": [], "format": {}}, "x.mp4")


# ------------------------------------------------------------------ encoder / engine discovery


def test_parse_encoder_list_and_select():
    text = (
        "Encoders:\n"
        " V....D libx264              libx264 H.264\n"
        " V....D hevc_nvenc           NVIDIA NVENC hevc encoder\n"
    )
    encs = vu.parse_encoder_list(text)
    assert "hevc_nvenc" in encs and "libx264" in encs
    assert vu.normalize_encoder_choice("auto") == "h264"
    assert vu.normalize_encoder_choice("hevc_nvenc") == "hevc"
    assert vu.normalize_encoder_choice("libx264") == "h264"
    assert vu.DEFAULT_ENCODER == "h264"
    both = encs + ["h264_nvenc"]
    assert vu.select_encoder("h264", both) == "h264_nvenc"
    assert vu.select_encoder("auto", both) == "h264_nvenc"
    assert vu.select_encoder("h264", ["libx264"]) == "libx264"
    assert vu.select_encoder("hevc", encs) == "hevc_nvenc"
    assert vu.select_encoder("hevc_nvenc", ["libx264"]) == "libx264"
    assert vu.select_encoder("hevc", ["libx264", "libx265"]) == "libx265"
    assert vu.select_encoder("libx264", both) == "h264_nvenc"
    assert vu.select_encoder("unknown", both) == "h264_nvenc"
    assert vu.select_encoder("auto", ["libx264"]) == "libx264"


def test_engine_supports_dn():
    assert vu.engine_supports_dn("  -dn                   denoise strength")
    assert not vu.engine_supports_dn("  -n model-name\n  -s scale")
    assert not vu.engine_supports_dn("")


def test_discover_windows_zip_url():
    releases = [
        {"assets": [{"name": "realesr-general-x4v3.pth", "browser_download_url": "http://x/a.pth"}]},
        {
            "assets": [
                {
                    "name": "realesrgan-ncnn-vulkan-20220424-ubuntu.zip",
                    "browser_download_url": "http://x/ubuntu.zip",
                },
                {
                    "name": "realesrgan-ncnn-vulkan-20220424-windows.zip",
                    "browser_download_url": "http://x/windows.zip",
                },
            ]
        },
    ]
    assert vu.discover_windows_zip_url(releases) == "http://x/windows.zip"
    assert vu.discover_windows_zip_url([]) is None


def test_find_realesrgan_prefers_path_then_tools(tmp_path: Path):
    exe = tmp_path / "bin" / "realesrgan-ncnn-vulkan.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"x")
    found = vu.find_realesrgan(which=lambda n: str(exe) if "realesrgan" in n else None, root=tmp_path)
    assert found == exe

    root = tmp_path / "proj"
    nested = root / "tools" / "realesrgan-ncnn-vulkan" / "realesrgan-ncnn-vulkan.exe"
    nested.parent.mkdir(parents=True)
    nested.write_bytes(b"y")
    found2 = vu.find_realesrgan(which=lambda _n: None, root=root)
    assert found2 == nested
    assert vu.find_realesrgan(which=lambda _n: None, root=tmp_path / "empty") is None


def test_ffmpeg_has_encoder():
    assert vu.ffmpeg_has_encoder(["hevc_nvenc", "libx264"], "hevc_nvenc")
    assert not vu.ffmpeg_has_encoder(["libx264"], "hevc_nvenc")


def test_is_video_file():
    assert vu.is_video_file("a.MP4")
    assert vu.is_video_file(Path("b.mkv"))
    assert not vu.is_video_file("c.jpg")
