"""Niche playbooks: what makes a clip work for a given audience on the For You feeds.

Each source gets a niche (picked on the Create page, or detected from its title and transcript).
The niche steers four things:

1. The clip picker: its hook playbook and the length sweet spot go into the highlight prompt,
   so the LLM looks for the moments *this* audience stops for.
2. The edit: caption style and how hard the punch-in zooms hit.
3. The post text: the caption voice and the starter hashtags.
4. The posting coach: when this audience scrolls (see coach.py; the niche shifts the prior).

Sources for the defaults are in docs/RESEARCH.md. Studies disagree on niche posting times, so
these are starting points that the coach replaces with your own results once you log posts.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

# A bump in the posting-time prior: (days 0=Mon..6=Sun, hour 0-23, weight, width in hours)
Bump = tuple[tuple[int, ...], int, float, float]
ALL_DAYS = (0, 1, 2, 3, 4, 5, 6)
WEEKDAYS = (0, 1, 2, 3, 4)
WEEKEND = (5, 6)


@dataclass(frozen=True)
class Niche:
    id: str
    label: str
    blurb: str
    keywords: tuple[str, ...]
    ideal_s: tuple[int, int]  # length sweet spot (hard bounds stay the job's min/max)
    preset: str  # caption style
    zoom: float  # punch-in strength; 1.0 = no zooms
    hook_playbook: str  # what stops a thumb in this niche (goes into the clip-picker prompt)
    avoid: str  # what flops or breaks rules in this niche
    caption_voice: str  # how post captions should sound
    hashtags: tuple[str, ...]  # starter tags (broad first)
    bumps: tuple[Bump, ...] = field(default=())  # posting-time shifts for this audience


NICHES: dict[str, Niche] = {
    n.id: n
    for n in [
        Niche(
            id="podcast",
            label="Podcasts & interviews",
            blurb="Talk shows, long interviews, general conversation.",
            keywords=("podcast", "episode", "guest", "interview", "show", "conversation"),
            ideal_s=(25, 55),
            preset="bold-pop",
            zoom=1.12,
            hook_playbook=(
                "Open on the single most surprising sentence: a bold opinion, a confession, a number, or a "
                "question the guest is about to answer. Story moments with a twist and heated disagreements "
                "beat polite agreement. The payoff is the answer, the reveal or the punchline."
            ),
            avoid="Intros, sponsor reads, inside jokes, and answers that need the question you cut off.",
            caption_voice="Curious and direct; tease the answer without giving it away.",
            hashtags=("#podcast", "#podcastclips", "#interview", "#storytime"),
        ),
        Niche(
            id="business",
            label="Business & entrepreneurship",
            blurb="Founders, sales, marketing, startups.",
            keywords=(
                "business",
                "company",
                "startup",
                "founder",
                "customers",
                "revenue",
                "sales",
                "marketing",
                "entrepreneur",
                "ceo",
                "brand",
                "profit",
                "employees",
                "hire",
            ),
            ideal_s=(30, 60),
            preset="podcast-pro",
            zoom=1.10,
            hook_playbook=(
                "Lead with a specific number, a costly mistake, or a contrarian rule ('Never hire...', "
                "'I lost $2M because...'). The payoff must be a concrete, usable lesson or framework. "
                "Specific beats inspirational."
            ),
            avoid="Vague motivation, self-promotion, product pitches, claims that need charts on screen.",
            caption_voice="Sharp and practical; name the lesson in plain words people would search for.",
            hashtags=("#business", "#entrepreneur", "#startup", "#sales", "#marketing", "#smallbusiness"),
            bumps=((WEEKDAYS, 8, 0.45, 1.5), (WEEKDAYS, 12, 0.35, 1.0), ((1, 2, 3), 17, 0.3, 1.5)),
        ),
        Niche(
            id="money",
            label="Money & investing",
            blurb="Personal finance, investing, real estate, crypto.",
            keywords=(
                "money",
                "invest",
                "investing",
                "stock",
                "stocks",
                "market",
                "real estate",
                "crypto",
                "bitcoin",
                "debt",
                "salary",
                "income",
                "million",
                "rich",
                "wealth",
                "retire",
                "tax",
            ),
            ideal_s=(30, 60),
            preset="podcast-pro",
            zoom=1.10,
            hook_playbook=(
                "Numbers stop the scroll: a salary, a net worth, a percentage, a 'by 30 you need...'. "
                "Myth-busting and 'the rich do X, you do Y' contrasts work. The payoff is the specific "
                "move or the surprising math."
            ),
            avoid="Anything that reads as personalised financial advice or a guaranteed return.",
            caption_voice="Clear and number-led; ask viewers what they would do with the money.",
            hashtags=("#money", "#investing", "#personalfinance", "#financialfreedom", "#realestate"),
            bumps=((WEEKDAYS, 7, 0.4, 1.5), (WEEKDAYS, 12, 0.3, 1.0), ((6,), 19, 0.35, 2.0)),
        ),
        Niche(
            id="self_improvement",
            label="Mindset & self-improvement",
            blurb="Discipline, habits, motivation, psychology.",
            keywords=(
                "discipline",
                "habit",
                "habits",
                "mindset",
                "motivation",
                "goals",
                "success",
                "confidence",
                "anxiety",
                "purpose",
                "morning",
                "dopamine",
                "lazy",
                "focus",
                "growth",
            ),
            ideal_s=(25, 50),
            preset="podcast-pro",
            zoom=1.12,
            hook_playbook=(
                "Call out the viewer ('If you're always tired...', 'Stop doing this'), or open on a hard "
                "truth said with conviction. A personal story that turns into a rule is the strongest "
                "shape. Payoff: one clear takeaway the viewer could apply today."
            ),
            avoid="Generic quotes anyone could say; clips with no specific example or story.",
            caption_voice="Second person, punchy; end with a question that makes people reflect or tag a friend.",
            hashtags=("#selfimprovement", "#mindset", "#discipline", "#motivation", "#habits"),
            bumps=((ALL_DAYS, 6, 0.45, 1.5), ((6,), 20, 0.45, 2.0), (WEEKDAYS, 21, 0.25, 1.5)),
        ),
        Niche(
            id="relationships",
            label="Dating & relationships",
            blurb="Dating advice, marriage, gender dynamics.",
            keywords=(
                "dating",
                "relationship",
                "girlfriend",
                "boyfriend",
                "wife",
                "husband",
                "marriage",
                "women",
                "men",
                "date",
                "love",
                "cheat",
                "cheating",
                "single",
                "ex",
                "partner",
                "attractive",
            ),
            ideal_s=(25, 50),
            preset="bold-pop",
            zoom=1.14,
            hook_playbook=(
                "Debate fuel: a strong opinion about men or women, a red/green flag, a stat that "
                "surprises one side, or a caller's wild story. Clips that split the comments win. "
                "Payoff: the verdict, the reaction, or the stat's reveal."
            ),
            avoid="Hateful or demeaning framing of a group, and anything that misrepresents what was said.",
            caption_voice="Provocative but fair; ask which side the viewer is on.",
            hashtags=("#relationships", "#dating", "#relationshipadvice", "#love", "#marriage"),
            bumps=((ALL_DAYS, 21, 0.5, 2.0), ((6,), 19, 0.3, 2.0)),
        ),
        Niche(
            id="comedy",
            label="Comedy & funny moments",
            blurb="Banter, bits, roasts, stand-up.",
            keywords=("funny", "laugh", "joke", "comedy", "bro", "dude", "crazy", "hilarious", "lmao", "bit"),
            ideal_s=(15, 35),
            preset="bold-pop",
            zoom=1.18,
            hook_playbook=(
                "Start one beat before the setup line so the joke has momentum; end exactly on the laugh "
                "or the reaction (a clean ending makes people rewatch). Fast back-and-forth banter, "
                "absurd hypotheticals and roasts beat long stories."
            ),
            avoid="Jokes that need earlier context; trailing silence after the punchline.",
            caption_voice="Deadpan or hyped, very short; never explain the joke.",
            hashtags=("#comedy", "#funny", "#podcastclips", "#lol"),
            bumps=((ALL_DAYS, 20, 0.45, 2.0), ((4, 5), 22, 0.4, 1.5)),
        ),
        Niche(
            id="gaming",
            label="Gaming & streams",
            blurb="Streamers, esports, game reactions.",
            keywords=(
                "game",
                "gaming",
                "stream",
                "chat",
                "twitch",
                "kick",
                "fortnite",
                "minecraft",
                "gta",
                "ranked",
                "clutch",
                "lobby",
                "boss",
                "player",
                "level",
            ),
            ideal_s=(15, 40),
            preset="bold-pop",
            zoom=1.06,
            hook_playbook=(
                "Open in the middle of the action or the rage: the clutch, the fail, the streamer's "
                "reaction to chat. The payoff is the outcome (win, loss, meltdown). Reactions and "
                "unexpected moments beat commentary."
            ),
            avoid="Menus, loading screens, long explanations of game mechanics.",
            caption_voice="Hype and slang-light; reference the game by name so search can find it.",
            hashtags=("#gaming", "#gamer", "#streamer", "#twitch"),
            bumps=((WEEKEND, 21, 0.5, 2.5), ((4,), 22, 0.4, 2.0), (WEEKDAYS, 16, 0.3, 1.5)),
        ),
        Niche(
            id="sports",
            label="Sports",
            blurb="Athletes, sports talk, hot takes.",
            keywords=(
                "nba",
                "nfl",
                "game",
                "season",
                "team",
                "coach",
                "player",
                "championship",
                "soccer",
                "football",
                "basketball",
                "ufc",
                "fight",
                "goat",
                "playoffs",
                "draft",
            ),
            ideal_s=(20, 45),
            preset="bold-pop",
            zoom=1.12,
            hook_playbook=(
                "Hot takes and GOAT debates, an athlete's untold story, a ranking that will anger a "
                "fanbase. Name the player in the first line. Payoff: the take, the reveal, the story's end."
            ),
            avoid="Broadcast footage the campaign doesn't license; takes that need stats on screen.",
            caption_voice="Name the athlete and team; invite the debate.",
            hashtags=("#sports", "#nba", "#nfl", "#football", "#basketball"),
            bumps=((ALL_DAYS, 20, 0.4, 2.0), (WEEKEND, 13, 0.35, 2.0), ((0, 3), 21, 0.25, 1.5)),
        ),
        Niche(
            id="tech",
            label="Tech & AI",
            blurb="AI, gadgets, software, the future.",
            keywords=(
                "ai",
                "artificial intelligence",
                "chatgpt",
                "robot",
                "tech",
                "technology",
                "software",
                "computer",
                "iphone",
                "apple",
                "google",
                "future",
                "code",
                "app",
                "model",
            ),
            ideal_s=(30, 60),
            preset="podcast-pro",
            zoom=1.10,
            hook_playbook=(
                "A prediction, a warning, or a 'most people don't know AI can...' reveal. Concrete "
                "demos and specific numbers beat hype. Payoff: what it means for the viewer's job, money "
                "or life."
            ),
            avoid="Jargon without explanation; clips that need a screen share the crop will hide.",
            caption_voice="Plain English, searchable product names, one forward-looking question.",
            hashtags=("#tech", "#ai", "#artificialintelligence", "#technology", "#chatgpt"),
            bumps=(((1, 2, 3), 12, 0.4, 2.0), (WEEKDAYS, 9, 0.3, 1.5)),
        ),
        Niche(
            id="health",
            label="Health & fitness",
            blurb="Training, nutrition, longevity, mental health.",
            keywords=(
                "gym",
                "workout",
                "protein",
                "diet",
                "fat",
                "muscle",
                "sleep",
                "health",
                "doctor",
                "fitness",
                "calories",
                "weight",
                "testosterone",
                "longevity",
                "cardio",
            ),
            ideal_s=(25, 50),
            preset="podcast-pro",
            zoom=1.12,
            hook_playbook=(
                "Myth-busting ('You don't need...'), a doctor or coach stating a surprising fact, or a "
                "body transformation story. The payoff is the specific protocol or the evidence."
            ),
            avoid="Medical claims the speaker doesn't back up; anything that reads as a diagnosis.",
            caption_voice="Evidence-led and practical; ask what the viewer's routine is.",
            hashtags=("#fitness", "#health", "#gym", "#nutrition", "#workout"),
            bumps=((ALL_DAYS, 6, 0.45, 1.5), (WEEKDAYS, 18, 0.4, 1.5), ((0, 2), 11, 0.25, 1.0)),
        ),
        Niche(
            id="storytime",
            label="Stories, true crime & drama",
            blurb="Wild stories, true crime, celebrity drama.",
            keywords=(
                "story",
                "happened",
                "police",
                "murder",
                "crazy",
                "prison",
                "court",
                "drama",
                "scam",
                "secret",
                "caught",
                "arrested",
                "celebrity",
            ),
            ideal_s=(40, 75),
            preset="podcast-pro",
            zoom=1.10,
            hook_playbook=(
                "Open with the most shocking line of the story ('He was dead for 4 minutes'), then let "
                "it unfold. Strong open loops hold viewers for longer clips. The payoff is the twist or "
                "the ending; never cut before it."
            ),
            avoid="Accusations the speaker doesn't make; graphic detail that platforms restrict.",
            caption_voice="Suspenseful; tease the twist and ask what the viewer would have done.",
            hashtags=("#storytime", "#truecrime", "#crazystory", "#drama"),
            bumps=((ALL_DAYS, 21, 0.5, 2.0), ((6,), 20, 0.3, 2.0)),
        ),
        Niche(
            id="news",
            label="News, politics & culture",
            blurb="Commentary, current events, culture debates.",
            keywords=(
                "president",
                "election",
                "government",
                "politics",
                "news",
                "war",
                "law",
                "economy",
                "country",
                "america",
                "culture",
                "media",
                "vote",
            ),
            ideal_s=(30, 60),
            preset="minimal",
            zoom=1.08,
            hook_playbook=(
                "A clear, quotable position on something people are already talking about, or a fact "
                "that reframes it. Payoff: the argument's conclusion. Fair, in-context quotes only."
            ),
            avoid=(
                "Out-of-context quotes, misleading hooks, and election misinformation: platforms "
                "limit reach on political content and campaigns often exclude it."
            ),
            caption_voice="Neutral framing of the speaker's position; ask for the viewer's view.",
            hashtags=("#news", "#politics", "#culture", "#currentevents"),
            bumps=((WEEKDAYS, 7, 0.4, 1.5), (WEEKDAYS, 18, 0.35, 2.0)),
        ),
        Niche(
            id="education",
            label="Education & science",
            blurb="Explainers, history, science, how things work.",
            keywords=(
                "science",
                "history",
                "brain",
                "universe",
                "learn",
                "study",
                "research",
                "explain",
                "theory",
                "fact",
                "space",
                "evolution",
                "psychology",
            ),
            ideal_s=(30, 60),
            preset="podcast-pro",
            zoom=1.10,
            hook_playbook=(
                "A 'did you know' fact with stakes, a question everyone gets wrong, or a mind-blowing "
                "comparison. Payoff: the explanation lands in one memorable line. Savable clips win here."
            ),
            avoid="Slow build-ups; clips that need diagrams the viewer can't see.",
            caption_voice="Curious and clear; ask viewers to save it or share it with someone.",
            hashtags=("#science", "#history", "#learnontiktok", "#education", "#facts"),
            bumps=(((2, 3), 14, 0.4, 3.0), (WEEKDAYS, 9, 0.3, 1.5)),
        ),
    ]
}

DEFAULT_NICHE = "podcast"


def get_niche(niche_id: str | None) -> Niche:
    return NICHES.get(niche_id or "", NICHES[DEFAULT_NICHE])


def _norm(text: str) -> str:
    return " " + re.sub(r"[^a-z0-9$% ]+", " ", text.lower()) + " "


def detect_niche(title: str, text: str) -> tuple[str, dict[str, float]]:
    """Best-matching niche for a source from its title and transcript, plus every niche's score.

    Keyword hits per 1,000 words, with title hits counted 25x (titles name the topic). Falls
    back to the general podcast niche when nothing stands out."""
    body = _norm(text[:60000])
    head = _norm(title)
    words = max(1, len(body.split()))
    counts = Counter(body.split())
    scores: dict[str, float] = {}
    for n in NICHES.values():
        if n.id == DEFAULT_NICHE:
            continue
        hits = 0.0
        for k in n.keywords:
            if " " in k:
                hits += body.count(f" {k} ") + 25 * head.count(f" {k} ")
            else:
                hits += counts.get(k, 0) + 25 * head.split().count(k)
        scores[n.id] = round(1000 * hits / words, 2)
    best = max(scores.items(), key=lambda kv: kv[1], default=(DEFAULT_NICHE, 0.0))
    # weak, generic evidence (a few "game"/"money" mentions in a chat) stays general
    return (best[0] if best[1] >= 4.0 else DEFAULT_NICHE), scores


def prompt_text(n: Niche) -> str:
    """The niche playbook as it goes into the clip-picker prompt."""
    lo, hi = n.ideal_s
    return (
        f"Niche: {n.label}. {n.blurb}\n"
        f"What stops this audience: {n.hook_playbook}\n"
        f"Sweet spot: {lo}–{hi} seconds (stay within the hard length rule either way).\n"
        f"Avoid: {n.avoid}"
    )


def public(n: Niche) -> dict:
    """The niche as the dashboard shows it."""
    return {
        "id": n.id,
        "label": n.label,
        "blurb": n.blurb,
        "ideal_s": list(n.ideal_s),
        "preset": n.preset,
        "zoom": n.zoom,
        "hook_playbook": n.hook_playbook,
        "avoid": n.avoid,
        "caption_voice": n.caption_voice,
        "hashtags": list(n.hashtags),
    }
