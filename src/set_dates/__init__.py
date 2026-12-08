"""Set date join: give undated sets (Brizm, ryser.id) a date by matching them to dated sets.

docs/web_scraper_design.md, "Set date join". Three methods, strongest first:

1. ``video_id``: the set's YouTube video id is on a dated 1001tracklists set (exact).
2. ``dj_tracks`` / ``tracks_only``: the DJ name and the tracklist overlap with a dated set
   (fuzzy, but the shared tracks make it hard to get wrong).
3. ``youtube_upload``: the video's upload date from the YouTube Data API (needs a key); an
   upload-date proxy, not the performance date.
4. ``dj_only``: the DJ name matches exactly one dated set on the same platform, with no shared
   tracks. Too often another set by the same DJ, so it only gives a ``candidate_date`` for
   review, never a ``set_date``.

Modules: ``match`` (pure matching), ``references`` (bronze / legacy frames -> ``SetInfo``),
``youtube`` (API client with a local cache), ``__main__`` (the command line).
"""
