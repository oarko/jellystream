"""Sub-channels — other versions of a channel, e.g. a low-bitrate one for phones."""

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.sql import func

from app.core.database import Base


class SubChannel(Base):
    """
    Another version of a channel's stream.

    It has no schedule, guide data, logo or on-screen graphic of its own: those
    are the channel's. Settings named like a Channel column override it; NULL
    means "same as the channel".
    """
    __tablename__ = "sub_channels"

    id             = Column(Integer, primary_key=True, index=True)
    channel_id     = Column(Integer, ForeignKey("channels.id", ondelete="CASCADE"), nullable=False, index=True)
    name           = Column(String(100), nullable=False)      # e.g. "Mobile"
    # 1-9, unique per channel. Becomes the decimal of the automatic number.
    position       = Column(Integer, nullable=False)
    channel_number = Column(String(10), nullable=True)        # NULL = automatic
    enabled        = Column(Boolean, nullable=False, default=True)
    # False keeps it out of the M3U and guide. The stream itself still works, for
    # a media server plugin that picks a version for each viewer.
    show_in_guide  = Column(Boolean, nullable=False, default=True)

    transcode_max_height = Column(Integer, nullable=True)
    output_range         = Column(String(10), nullable=True)
    output_audio         = Column(String(20), nullable=True)
    transcode_preset     = Column(String(20), nullable=True)
    hwaccel              = Column(String(20), nullable=True)
    hwaccel_device       = Column(String(255), nullable=True)   # belongs to hwaccel
    decode_hwaccel       = Column(String(20), nullable=True)
    decode_device        = Column(String(255), nullable=True)   # belongs to decode_hwaccel

    captions             = Column(String(10), nullable=True)
    caption_language     = Column(String(10), nullable=True)

    # Upper limit for the whole stream (video + audio + overhead). NULL = none.
    max_bitrate_kbps    = Column(Integer, nullable=True)
    # Also stay under the media server's limit for remote viewers.
    follow_remote_limit = Column(Boolean, nullable=False, default=False)
    # Whose limit to follow. NULL = the lowest of any user.
    follow_user_id      = Column(String(255), nullable=True)
    follow_user_name    = Column(String(255), nullable=True)
    # Used while the media server can't be reached. 0 = it had no limit, NULL = never read.
    last_limit_kbps     = Column(Integer, nullable=True)

    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())
