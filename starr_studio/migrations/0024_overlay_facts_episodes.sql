-- Shows now take their media facts from their episodes, and seasons are drawn too: drop the cached facts, whose shows
-- hold none (they were read before episodes were), so every title is read from Plex again.
DELETE FROM overlay_facts;
