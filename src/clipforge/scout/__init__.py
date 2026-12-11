"""Campaign scout: find the clipping campaigns most likely to pay, every day.

Reads the public campaign pages of clipping marketplaces (Content Rewards, Vyro), estimates the
expected payout per clip from each campaign's own view data, and writes a ranked daily report to
data/scout/{date}/. See `clipforge scout --help`.
"""
