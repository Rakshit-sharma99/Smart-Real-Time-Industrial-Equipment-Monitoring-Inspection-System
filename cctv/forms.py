import uuid
from pathlib import Path

from django import forms
from django.conf import settings
from django.utils.text import slugify

from core.forms import BootstrapFormMixin

from .models import Camera

VIDEO_TYPES = {".mp4", ".webm", ".mov", ".ogv"}
MAX_VIDEO_BYTES = 300 * 1024 * 1024  # 300 MB
VIDEO_FOLDER = "cctv_videos"  # inside MEDIA_ROOT


class CameraForm(BootstrapFormMixin, forms.ModelForm):
    video = forms.FileField(
        label="Or upload a video file", required=False,
        widget=forms.ClearableFileInput(attrs={"accept": ",".join(sorted(VIDEO_TYPES))}),
        help_text="MP4, WebM, MOV or OGV, up to 300 MB. It plays in a loop like a camera, and the AI analyses it once "
                  "(about a minute per minute of video).",
    )

    class Meta:
        model = Camera
        fields = ["name", "source_type", "source", "video", "is_active", "detection_interval_seconds",
                  "min_confidence", "frames_to_confirm"]
        widgets = {"source": forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"})}

    def __init__(self, *args, restaurant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.restaurant = restaurant
        self.fields["source"].required = False
        self.fields["source"].help_text = (
            "An rtsp:// or http(s):// address, a webcam number such as 0, or the path of a video file on this "
            "computer. Leave it empty when you upload a video below."
        )
        if self.instance.pk and "://" in (self.instance.source or ""):
            self.fields["source"].help_text = (
                f"Current: {self.instance.masked_source} (credentials hidden). Enter the full URL again to change it."
            )

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        clash = Camera.objects.filter(restaurant=self.restaurant, name__iexact=name)
        if self.instance.pk:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError("A camera with this name already exists.")
        return name

    def clean_video(self):
        video = self.cleaned_data.get("video")
        if not video:
            return None
        if Path(video.name).suffix.lower() not in VIDEO_TYPES:
            raise forms.ValidationError("Upload an MP4, WebM, MOV or OGV video.")
        if video.size > MAX_VIDEO_BYTES:
            raise forms.ValidationError("This video is larger than 300 MB. Upload a shorter clip.")
        return video

    def clean(self):
        data = super().clean()
        video = data.get("video")
        source = (data.get("source") or "").strip()
        if video:
            data["source_type"] = Camera.SourceType.FILE
            self.instance.source_type = Camera.SourceType.FILE
            return data
        if not source:
            if self.instance.pk and self.instance.source:
                # Editing other settings: keep the current source and its type.
                data["source"] = self.instance.source
                data["source_type"] = self.instance.source_type
                return data
            self.add_error("source", "Enter where the video comes from, or upload a video file below.")
            return data
        if data.get("source_type") == Camera.SourceType.FILE:
            path = Path(source)
            full = path if path.is_absolute() else Path(settings.BASE_DIR) / path
            if not full.is_file():
                self.add_error("source", "There is no video file at that path on this computer. Upload the video below instead.")
            elif full.suffix.lower() not in VIDEO_TYPES:
                self.add_error("source", "That file is not a supported video (MP4, WebM, MOV or OGV).")
        return data

    def save(self, commit=True):
        camera = super().save(commit=False)
        video = self.cleaned_data.get("video")
        if video:
            folder = Path(settings.MEDIA_ROOT) / VIDEO_FOLDER
            folder.mkdir(parents=True, exist_ok=True)
            stem = slugify(Path(video.name).stem)[:40] or "video"
            target = folder / f"{stem}-{uuid.uuid4().hex[:8]}{Path(video.name).suffix.lower()}"
            with target.open("wb") as out:
                for chunk in video.chunks():
                    out.write(chunk)
            camera.source_type = Camera.SourceType.FILE
            try:
                camera.source = target.relative_to(settings.BASE_DIR).as_posix()
            except ValueError:
                camera.source = str(target)
        if commit:
            camera.save()
        return camera
