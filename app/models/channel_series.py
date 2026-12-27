"""Per-channel series ordering — which series play in order, and how far along."""

from sqlalchemy import Column, Integer, String, ForeignKey

from app.core.database import Base


class ChannelOrderedSeries(Base):
    """A series the user chose to play in episode order on a channel."""
    __tablename__ = "channel_ordered_series"

    id          = Column(Integer, primary_key=True, index=True)
    channel_id  = Column(Integer, ForeignKey("channels.id", ondelete="CASCADE"), nullable=False, index=True)
    series_key  = Column(String(255), nullable=False)   # media server's series ID
    series_name = Column(String(255), nullable=False)   # for display, and to re-match if the ID changes


class ChannelSeriesProgress(Base):
    """
    The last fully aired episode of an in-order series.

    Only written when a schedule is wiped ("Regenerate Schedule"), so the new
    one carries on from what viewers have actually seen. Otherwise the position
    comes from the schedule entries themselves.
    """
    __tablename__ = "channel_series_progress"

    id             = Column(Integer, primary_key=True, index=True)
    channel_id     = Column(Integer, ForeignKey("channels.id", ondelete="CASCADE"), nullable=False, index=True)
    series_key     = Column(String(255), nullable=False)
    series_name    = Column(String(255), nullable=False)
    media_item_id  = Column(String(255), nullable=False)
    season_number  = Column(Integer, nullable=True)
    episode_number = Column(Integer, nullable=True)
