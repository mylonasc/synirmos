"""Curated Drammar scene annotations grounded in verbatim Conan Doyle quotes.

Kept separate from ``pipeline.py`` so the executable walkthrough remains focused
on Synirmos 0.6.1's library seams rather than 700 lines of novel fixtures. Every
quote is re-verified byte-for-byte against the SHA-256-pinned public-domain text
in ``assets/hound_of_the_baskervilles.txt`` during extraction and publication.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from synirmos.core.extraction import ClaimPolarity
from synirmos.core.temporal import ValidInterval

# Story-world timestamps (1889): valid time is strictly independent of discourse/reading time.
STORY_START = datetime(1889, 5, 4, tzinfo=UTC)
MAY_5 = datetime(1889, 5, 5, tzinfo=UTC)
OCT_1 = datetime(1889, 10, 1, tzinfo=UTC)
OCT_2 = datetime(1889, 10, 2, tzinfo=UTC)
OCT_3 = datetime(1889, 10, 3, tzinfo=UTC)
OCT_4 = datetime(1889, 10, 4, tzinfo=UTC)
OCT_5 = datetime(1889, 10, 5, tzinfo=UTC)
OCT_6 = datetime(1889, 10, 6, tzinfo=UTC)
OCT_15 = datetime(1889, 10, 15, tzinfo=UTC)

WATSON_BELIEF_WORLD = "belief:watson"


@dataclass(frozen=True)
class EntitySpec:
    """One Drammar entity grounded in an exact quote inside a chapter chunk."""

    role_id: str
    local_key: str
    name: str
    class_id: str
    quote: str
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RelationSpec:
    """One Drammar relation grounded in an exact quote inside a chapter chunk."""

    local_key: str
    subject_key: str
    predicate_id: str
    object_key: str
    quote: str
    polarity: ClaimPolarity = ClaimPolarity.POSITIVE
    epistemic_world: str = "world"
    holder_agent_id: str | None = None
    valid_interval: ValidInterval | None = None


@dataclass(frozen=True)
class SceneAnnotation:
    """One chapter scene: anchor quote selects the exact chunk occurrence."""

    scene_id: str
    chapter: int
    anchor_quote: str
    entities: tuple[EntitySpec, ...]
    relations: tuple[RelationSpec, ...]


def scene_annotations() -> tuple[SceneAnnotation, ...]:
    """Curated Drammar story units grounded in exact verbatim quotes from the novel."""

    return (
        SceneAnnotation(
            scene_id="unit_1_sir_charles_death",
            chapter=2,
            anchor_quote="On the fourth of May Sir Charles had declared his",
            entities=(
                EntitySpec(
                    "timeline:main",
                    "tl",
                    "Baskerville Investigation Timeline",
                    "onto:timeline",
                    "On the fourth of May Sir Charles",
                ),
                EntitySpec(
                    "unit:1_charles_death",
                    "u1",
                    "Unit 1: Death of Sir Charles in the Yew Alley",
                    "onto:unit",
                    "On the fourth of May Sir Charles had declared his",
                    attributes={"onto:chapter_number": 2},
                ),
                EntitySpec(
                    "agent:sir_charles",
                    "charles",
                    "Sir Charles Baskerville",
                    "onto:victim",
                    "Sir Charles",
                ),
                EntitySpec(
                    "asset:baskerville_estate",
                    "estate",
                    "Baskerville Estate",
                    "onto:estate_asset",
                    "Baskerville Hall",
                ),
                EntitySpec(
                    "location:yew_alley",
                    "yew_alley",
                    "Yew Alley at Baskerville Hall",
                    "onto:location",
                    "yew alley of Baskerville Hall",
                    attributes={"onto:region": "Devonshire"},
                ),
                EntitySpec(
                    "state:sir_charles_dead",
                    "s_dead",
                    "Sir Charles dies in the Yew Alley",
                    "onto:state_of_affairs",
                    "nocturnal walk",
                ),
            ),
            relations=(
                RelationSpec("r_u1_tl", "u1", "onto:in_timeline", "tl", "On the fourth of May"),
                RelationSpec(
                    "r_u1_loc",
                    "u1",
                    "onto:takes_place_at",
                    "yew_alley",
                    "yew alley",
                    valid_interval=ValidInterval(start=STORY_START, end=MAY_5),
                ),
                RelationSpec(
                    "r_ch_asset", "charles", "onto:holds_asset", "estate", "Baskerville Hall"
                ),
                RelationSpec("r_st_u1", "s_dead", "onto:occurs_in_unit", "u1", "nocturnal walk"),
            ),
        ),
        SceneAnnotation(
            scene_id="unit_1b_hound_footprints",
            chapter=2,
            anchor_quote="Mr. Holmes, they were the footprints of a gigantic hound!",
            entities=(
                EntitySpec(
                    "agent:holmes",
                    "holmes",
                    "Sherlock Holmes",
                    "onto:investigator",
                    "Mr. Holmes",
                ),
                EntitySpec(
                    "clue:gigantic_hound",
                    "hound",
                    "The Gigantic Hound",
                    "onto:physical_clue",
                    "footprints of a gigantic hound",
                ),
                EntitySpec(
                    "unit:1_charles_death",
                    "u1",
                    "Unit 1: Death of Sir Charles in the Yew Alley",
                    "onto:unit",
                    "Mr. Holmes, they were the footprints of a gigantic hound!",
                    attributes={"onto:chapter_number": 2},
                ),
                EntitySpec(
                    "unit:2_succession_briefing",
                    "u2",
                    "Unit 2: Baskerville Succession Briefing",
                    "onto:unit",
                    "Mr. Holmes",
                    attributes={"onto:chapter_number": 3},
                ),
            ),
            relations=(
                RelationSpec(
                    "r_u1_u2",
                    "u1",
                    "onto:precedes",
                    "u2",
                    "Mr. Holmes, they were the footprints of a gigantic hound!",
                ),
            ),
        ),
        SceneAnnotation(
            scene_id="unit_2_succession_line",
            chapter=3,
            anchor_quote="The only other kinsman whom we have been able to trace was",
            entities=(
                EntitySpec(
                    "agent:rodger_baskerville_heir",
                    "rodger_heir",
                    "Rodger Baskerville Line",
                    "onto:agent",
                    "Rodger Baskerville",
                ),
                EntitySpec(
                    "agent:sir_henry",
                    "henry",
                    "Sir Henry Baskerville",
                    "onto:victim",
                    "this lad Henry",
                ),
                EntitySpec(
                    "asset:baskerville_estate",
                    "estate",
                    "Baskerville Estate",
                    "onto:estate_asset",
                    "Sir Charles",
                ),
                EntitySpec(
                    "unit:2_succession_briefing",
                    "u2",
                    "Unit 2: Baskerville Succession Briefing",
                    "onto:unit",
                    "The only other kinsman whom we have been able to trace was",
                    attributes={"onto:chapter_number": 3},
                ),
                EntitySpec(
                    "unit:3_london_warning",
                    "u3",
                    "Unit 3: London Warning Letter and Regent Street Shadowing",
                    "onto:unit",
                    "this lad Henry",
                    attributes={"onto:chapter_number": 4},
                ),
            ),
            relations=(
                RelationSpec(
                    "r_henry_asset",
                    "henry",
                    "onto:holds_asset",
                    "estate",
                    "father of this lad Henry",
                ),
                RelationSpec(
                    "r_rodger_heir",
                    "rodger_heir",
                    "onto:next_heir_of",
                    "estate",
                    "Rodger Baskerville",
                ),
                RelationSpec(
                    "r_u2_u3",
                    "u2",
                    "onto:precedes",
                    "u3",
                    "The only other kinsman whom we have been able to trace was",
                ),
            ),
        ),
        SceneAnnotation(
            scene_id="unit_3_london_warning",
            chapter=4,
            anchor_quote="As you value your life or your reason keep away from the moor.",
            entities=(
                EntitySpec(
                    "agent:sir_henry",
                    "henry",
                    "Sir Henry Baskerville",
                    "onto:victim",
                    "Sir Henry Baskerville",
                ),
                EntitySpec(
                    "agent:holmes",
                    "holmes",
                    "Sherlock Holmes",
                    "onto:investigator",
                    "Mr.\n      Holmes",
                ),
                EntitySpec(
                    "goal:protect_sir_henry",
                    "g_protect",
                    "Protect Sir Henry and Unmask the Plotter",
                    "onto:goal",
                    "As you value your life or your reason keep away from the moor.",
                ),
                EntitySpec(
                    "plan:protect_sir_henry",
                    "p_protect",
                    "Holmes's Secret Investigation and Ambush Plan",
                    "onto:executable_plan",
                    "As you value your life or your reason",
                    attributes={"onto:is_covert": True},
                ),
                EntitySpec(
                    "clue:warning_letter",
                    "letter",
                    "Cut-Out Warning Letter",
                    "onto:physical_clue",
                    "As you value your life or your reason keep away from the moor.",
                ),
                EntitySpec(
                    "unit:3_london_warning",
                    "u3",
                    "Unit 3: London Warning Letter and Regent Street Shadowing",
                    "onto:unit",
                    "keep away from the moor.",
                    attributes={"onto:chapter_number": 4},
                ),
                EntitySpec(
                    "unit:4_merripit_deception",
                    "u4",
                    "Unit 4: Merripit House Deception and Beryl's Warning",
                    "onto:unit",
                    "Sir Henry Baskerville",
                    attributes={"onto:chapter_number": 7},
                ),
            ),
            relations=(
                RelationSpec(
                    "r_holmes_protects",
                    "holmes",
                    "onto:protects",
                    "henry",
                    "Sir Henry Baskerville",
                ),
                RelationSpec(
                    "r_holmes_goal",
                    "holmes",
                    "onto:has_goal",
                    "g_protect",
                    "As you value your life or your reason",
                ),
                RelationSpec(
                    "r_goal_plan_protect",
                    "g_protect",
                    "onto:motivates_plan",
                    "p_protect",
                    "keep away from the moor.",
                ),
                RelationSpec(
                    "r_u3_u4",
                    "u3",
                    "onto:precedes",
                    "u4",
                    "As you value your life or your reason keep away from the moor.",
                ),
            ),
        ),
        # Alibi event: Regent Street Shadowing occurred in London on Oct 3, 1889 (Ch. 4).
        SceneAnnotation(
            scene_id="unit_3b_regent_street_shadowing",
            chapter=4,
            anchor_quote="and the cab flew madly off down Regent Street.",
            entities=(
                EntitySpec(
                    "action:regent_street_shadowing",
                    "act_shadow",
                    "Regent Street Shadowing",
                    "onto:action",
                    "the cab flew madly off down Regent Street.",
                    attributes={"onto:is_covert": True},
                ),
                EntitySpec(
                    "location:london",
                    "london",
                    "London",
                    "onto:location",
                    "Regent Street",
                    attributes={"onto:region": "London"},
                ),
            ),
            relations=(
                RelationSpec(
                    "r_shadow_london",
                    "act_shadow",
                    "onto:takes_place_at",
                    "london",
                    "the cab flew madly off down Regent Street.",
                    valid_interval=ValidInterval(start=OCT_3, end=OCT_4),
                ),
            ),
        ),
        # Alibi proof: Barrymore verified at Baskerville Hall on Oct 1-5, 1889 (Ch. 5 telegram).
        SceneAnnotation(
            scene_id="unit_3c_barrymore_telegram_alibi",
            chapter=5,
            anchor_quote="Have just heard that Barrymore is at the Hall.",
            entities=(
                EntitySpec(
                    "agent:barrymore",
                    "barrymore",
                    "Barrymore",
                    "onto:suspect",
                    "Barrymore",
                ),
                EntitySpec(
                    "location:baskerville_hall",
                    "hall",
                    "Baskerville Hall",
                    "onto:location",
                    "the Hall",
                    attributes={"onto:region": "Devonshire"},
                ),
            ),
            relations=(
                RelationSpec(
                    "r_barrymore_hall",
                    "barrymore",
                    "onto:located_at",
                    "hall",
                    "Have just heard that Barrymore is at the Hall.",
                    valid_interval=ValidInterval(start=OCT_1, end=OCT_5),
                ),
            ),
        ),
        SceneAnnotation(
            scene_id="unit_4a_sister_deception",
            chapter=7,
            anchor_quote="introducing you to my sister",
            entities=(
                EntitySpec(
                    "agent:stapleton",
                    "stapleton",
                    "Jack Stapleton",
                    "onto:suspect",
                    "introducing you to my sister",
                ),
                EntitySpec(
                    "agent:beryl_stapleton",
                    "beryl",
                    "Beryl Stapleton",
                    "onto:conflicted_ally",
                    "my sister",
                ),
                EntitySpec(
                    "agent:watson",
                    "watson",
                    "Dr. Watson",
                    "onto:investigator",
                    "My first thought was that I should be by Sir Henry",
                ),
                EntitySpec(
                    "belief:beryl_is_sister",
                    "b_sister",
                    "Belief: Miss Stapleton is Jack Stapleton's sister",
                    "onto:belief",
                    "introducing you to my sister",
                ),
            ),
            relations=(
                RelationSpec(
                    "r_stap_deceives_watson",
                    "stapleton",
                    "onto:deceives",
                    "watson",
                    "introducing you to my sister",
                ),
                RelationSpec(
                    "r_watson_belief",
                    "watson",
                    "onto:holds_belief",
                    "b_sister",
                    "introducing you to my sister",
                ),
                # Native epistemic claim scoped to Watson's belief world (never leaks to world truth).
                RelationSpec(
                    "r_watson_believes_sibling",
                    "beryl",
                    "onto:sibling_of",
                    "stapleton",
                    "introducing you to my sister",
                    epistemic_world=WATSON_BELIEF_WORLD,
                    holder_agent_id="agent:watson",
                ),
            ),
        ),
        SceneAnnotation(
            scene_id="unit_4b_beryl_warning",
            chapter=7,
            anchor_quote="Go back to London! Start tonight! Get away from",
            entities=(
                EntitySpec(
                    "agent:beryl_stapleton",
                    "beryl",
                    "Beryl Stapleton",
                    "onto:conflicted_ally",
                    "Go back to London! Start tonight!",
                ),
                EntitySpec(
                    "agent:sir_henry",
                    "henry",
                    "Sir Henry Baskerville",
                    "onto:victim",
                    "for\n      your own good",
                ),
                EntitySpec(
                    "value:human_life",
                    "val_life",
                    "Sanctity of Innocent Human Life",
                    "onto:value",
                    "Get away from\n      this place at all costs!",
                ),
                EntitySpec(
                    "unit:4_merripit_deception",
                    "u4",
                    "Unit 4: Merripit House Deception and Beryl's Warning",
                    "onto:unit",
                    "Go back to London! Start tonight!",
                    attributes={"onto:chapter_number": 7},
                ),
                EntitySpec(
                    "unit:5_revelations",
                    "u5",
                    "Unit 5: Hidden Wife and Portrait Revelations",
                    "onto:unit",
                    "Hush, my brother is coming!",
                    attributes={"onto:chapter_number": 13},
                ),
            ),
            relations=(
                RelationSpec(
                    "r_beryl_value",
                    "beryl",
                    "onto:engages_value",
                    "val_life",
                    "Get away from\n      this place at all costs!",
                ),
                RelationSpec(
                    "r_beryl_protects",
                    "beryl",
                    "onto:protects",
                    "henry",
                    "Go back to London! Start tonight!",
                ),
                RelationSpec(
                    "r_u4_u5",
                    "u4",
                    "onto:precedes",
                    "u5",
                    "Hush, my brother is coming!",
                ),
            ),
        ),
        SceneAnnotation(
            scene_id="unit_4c_selden_subplot",
            chapter=9,
            anchor_quote="The escaped convict, sir—Selden, the criminal.",
            entities=(
                EntitySpec(
                    "agent:barrymore",
                    "barrymore",
                    "Barrymore",
                    "onto:suspect",
                    "Barrymore",
                ),
                EntitySpec(
                    "goal:shelter_selden",
                    "g_selden",
                    "Keep Eliza's brother Selden alive on the moor",
                    "onto:goal",
                    "The escaped convict, sir—Selden, the criminal.",
                ),
                EntitySpec(
                    "plan:shelter_selden",
                    "p_selden",
                    "Barrymore's Secret Signal and Food Plan",
                    "onto:executable_plan",
                    "my secret",
                    attributes={"onto:is_covert": True},
                ),
                EntitySpec(
                    "plan:protect_sir_henry",
                    "p_protect",
                    "Holmes's Secret Investigation and Ambush Plan",
                    "onto:executable_plan",
                    "The escaped convict",
                    attributes={"onto:is_covert": True},
                ),
            ),
            relations=(
                RelationSpec(
                    "r_barry_goal",
                    "barrymore",
                    "onto:has_goal",
                    "g_selden",
                    "The escaped convict, sir—Selden, the criminal.",
                ),
                RelationSpec(
                    "r_barry_plan",
                    "g_selden",
                    "onto:motivates_plan",
                    "p_selden",
                    "my secret",
                ),
                RelationSpec(
                    "r_selden_conflict",
                    "p_selden",
                    "onto:in_conflict_with",
                    "p_protect",
                    "The escaped convict, sir—Selden, the criminal.",
                ),
            ),
        ),
        SceneAnnotation(
            scene_id="unit_5a_wife_revelation",
            chapter=12,
            anchor_quote="The lady who has passed here as Miss Stapleton is",
            entities=(
                EntitySpec(
                    "agent:beryl_stapleton",
                    "beryl",
                    "Beryl Stapleton",
                    "onto:conflicted_ally",
                    "Miss Stapleton",
                ),
                EntitySpec(
                    "agent:stapleton",
                    "stapleton",
                    "Jack Stapleton",
                    "onto:suspect",
                    "his wife",
                ),
                EntitySpec(
                    "belief:beryl_is_sister",
                    "b_sister",
                    "Belief: Miss Stapleton is Jack Stapleton's sister",
                    "onto:belief",
                    "passed here as Miss Stapleton",
                ),
                EntitySpec(
                    "state:beryl_is_wife",
                    "s_wife",
                    "Beryl is actually Stapleton's wife",
                    "onto:state_of_affairs",
                    "in reality his wife.",
                ),
            ),
            relations=(
                RelationSpec(
                    "r_beryl_bound",
                    "beryl",
                    "onto:bound_to",
                    "stapleton",
                    "in reality his wife.",
                ),
                RelationSpec(
                    "r_belief_contradicted",
                    "b_sister",
                    "onto:contradicts_state",
                    "s_wife",
                    "in reality his wife.",
                ),
                # Explicit world-state refutation (NEGATIVE polarity): excluded from ordinary retrieval.
                RelationSpec(
                    "r_not_siblings",
                    "beryl",
                    "onto:sibling_of",
                    "stapleton",
                    "in reality his wife.",
                    polarity=ClaimPolarity.NEGATIVE,
                ),
            ),
        ),
        SceneAnnotation(
            scene_id="unit_5b_portrait_revelation",
            chapter=13,
            anchor_quote="fellow is a Baskerville—that is evident.",
            entities=(
                EntitySpec(
                    "agent:stapleton",
                    "stapleton",
                    "Jack Stapleton",
                    "onto:suspect",
                    "fellow is a Baskerville—that is evident.",
                ),
                EntitySpec(
                    "goal:acquire_baskerville_estate",
                    "g_estate",
                    "Acquire the Baskerville Estate by Succession",
                    "onto:goal",
                    "With designs upon the succession.",
                ),
                EntitySpec(
                    "plan:murder_heirs",
                    "p_murder",
                    "Stapleton's Spectral Hound Murder Plan",
                    "onto:executable_plan",
                    "With designs upon the succession.",
                    attributes={"onto:is_covert": True},
                ),
                EntitySpec(
                    "plan:protect_sir_henry",
                    "p_protect",
                    "Holmes's Secret Investigation and Ambush Plan",
                    "onto:executable_plan",
                    "We have him, Watson",
                    attributes={"onto:is_covert": True},
                ),
                EntitySpec(
                    "asset:baskerville_estate",
                    "estate",
                    "Baskerville Estate",
                    "onto:estate_asset",
                    "succession",
                ),
                EntitySpec(
                    "value:human_life",
                    "val_life",
                    "Sanctity of Innocent Human Life",
                    "onto:value",
                    "With designs upon the succession.",
                ),
                EntitySpec(
                    "unit:5_revelations",
                    "u5",
                    "Unit 5: Hidden Wife and Portrait Revelations",
                    "onto:unit",
                    "fellow is a Baskerville—that is evident.",
                    attributes={"onto:chapter_number": 13},
                ),
                EntitySpec(
                    "unit:6_merripit_ambush",
                    "u6",
                    "Unit 6: Ambush at Merripit House and Destruction of the Hound",
                    "onto:unit",
                    "before tomorrow night",
                    attributes={"onto:chapter_number": 14},
                ),
            ),
            relations=(
                RelationSpec(
                    "r_stap_goal",
                    "stapleton",
                    "onto:has_goal",
                    "g_estate",
                    "With designs upon the succession.",
                ),
                RelationSpec(
                    "r_goal_targets_estate",
                    "g_estate",
                    "onto:targets_asset",
                    "estate",
                    "With designs upon the succession.",
                ),
                RelationSpec(
                    "r_goal_plan_murder",
                    "g_estate",
                    "onto:motivates_plan",
                    "p_murder",
                    "With designs upon the succession.",
                ),
                RelationSpec(
                    "r_murder_conflict_protect",
                    "p_murder",
                    "onto:in_conflict_with",
                    "p_protect",
                    "We have him, Watson",
                ),
                RelationSpec(
                    "r_murder_threatens_life",
                    "p_murder",
                    "onto:threatens_value",
                    "val_life",
                    "With designs upon the succession.",
                ),
                RelationSpec(
                    "r_u5_u6",
                    "u5",
                    "onto:precedes",
                    "u6",
                    "before tomorrow night",
                ),
            ),
        ),
        SceneAnnotation(
            scene_id="unit_6_ambush_climax",
            chapter=14,
            anchor_quote="But the next instant Holmes had emptied five barrels of his",
            entities=(
                EntitySpec(
                    "agent:holmes",
                    "holmes",
                    "Sherlock Holmes",
                    "onto:investigator",
                    "Holmes",
                ),
                EntitySpec(
                    "plan:protect_sir_henry",
                    "p_protect",
                    "Holmes's Secret Investigation and Ambush Plan",
                    "onto:executable_plan",
                    "Holmes had emptied five barrels",
                    attributes={"onto:is_covert": True},
                ),
                EntitySpec(
                    "action:shoot_hound",
                    "act_shoot",
                    "Holmes shoots the phosphorus hound",
                    "onto:action",
                    "emptied five barrels of his",
                    attributes={"onto:is_covert": False},
                ),
                EntitySpec(
                    "state:hound_destroyed",
                    "s_hound_dead",
                    "The spectral hound is killed and Sir Henry is saved",
                    "onto:state_of_affairs",
                    "fell limp upon its side.",
                ),
                EntitySpec(
                    "goal:acquire_baskerville_estate",
                    "g_estate",
                    "Acquire the Baskerville Estate by Succession",
                    "onto:goal",
                    "fell limp upon its side.",
                ),
                EntitySpec(
                    "goal:protect_sir_henry",
                    "g_protect",
                    "Protect Sir Henry and Unmask the Plotter",
                    "onto:goal",
                    "Holmes had emptied five barrels",
                ),
                EntitySpec(
                    "unit:6_merripit_ambush",
                    "u6",
                    "Unit 6: Ambush at Merripit House and Destruction of the Hound",
                    "onto:unit",
                    "Holmes had emptied five barrels",
                    attributes={"onto:chapter_number": 14},
                ),
            ),
            relations=(
                RelationSpec(
                    "r_holmes_exec_shoot",
                    "holmes",
                    "onto:executes_action",
                    "act_shoot",
                    "Holmes had emptied five barrels",
                ),
                RelationSpec(
                    "r_plan_step_shoot",
                    "p_protect",
                    "onto:has_plan_step",
                    "act_shoot",
                    "emptied five barrels of his",
                ),
                RelationSpec(
                    "r_shoot_effect",
                    "act_shoot",
                    "onto:has_effect",
                    "s_hound_dead",
                    "fell limp upon its side.",
                ),
                RelationSpec(
                    "r_effect_frustrates",
                    "s_hound_dead",
                    "onto:frustrates_goal",
                    "g_estate",
                    "fell limp upon its side.",
                ),
                RelationSpec(
                    "r_effect_achieves",
                    "s_hound_dead",
                    "onto:achieves_goal",
                    "g_protect",
                    "Holmes had emptied five barrels",
                ),
                RelationSpec(
                    "r_shoot_in_u6",
                    "act_shoot",
                    "onto:occurs_in_unit",
                    "u6",
                    "emptied five barrels of his",
                ),
            ),
        ),
        SceneAnnotation(
            scene_id="unit_7_retrospection_means",
            chapter=15,
            anchor_quote="Here he kennelled it and waited",
            entities=(
                EntitySpec(
                    "agent:stapleton",
                    "stapleton",
                    "Jack Stapleton",
                    "onto:suspect",
                    "Stapleton",
                ),
                EntitySpec(
                    "clue:gigantic_hound",
                    "hound",
                    "The Gigantic Hound",
                    "onto:physical_clue",
                    "Here he kennelled it and waited",
                ),
                EntitySpec(
                    "location:grimpen_mire",
                    "mire",
                    "Grimpen Mire",
                    "onto:location",
                    "Grimpen Mire",
                    attributes={"onto:region": "Devonshire"},
                ),
                EntitySpec(
                    "action:kennel_and_release_hound",
                    "act_kennel",
                    "Stapleton kennels the hound in Grimpen Mire",
                    "onto:action",
                    "Here he kennelled it and waited",
                    attributes={"onto:is_covert": True},
                ),
            ),
            relations=(
                RelationSpec(
                    "r_stap_controls_hound",
                    "stapleton",
                    "onto:controls_instrument",
                    "hound",
                    "Here he kennelled it and waited",
                ),
                RelationSpec(
                    "r_stap_orchestrates",
                    "stapleton",
                    "onto:orchestrates",
                    "act_kennel",
                    "Here he kennelled it and waited",
                ),
                RelationSpec(
                    "r_kennel_loc",
                    "act_kennel",
                    "onto:takes_place_at",
                    "mire",
                    "Grimpen Mire",
                    valid_interval=ValidInterval(start=OCT_6, end=OCT_15),
                ),
            ),
        ),
        # Flashback alibi proof: Ch. 15 reveals Stapleton lodged in London on Oct 2-5, 1889!
        SceneAnnotation(
            scene_id="unit_7b_stapleton_london_retrospection",
            chapter=15,
            anchor_quote="Mexborough Private Hotel, in Craven",
            entities=(
                EntitySpec(
                    "agent:stapleton",
                    "stapleton",
                    "Jack Stapleton",
                    "onto:suspect",
                    "he took her to London with him.",
                ),
                EntitySpec(
                    "location:london",
                    "london",
                    "London",
                    "onto:location",
                    "London",
                    attributes={"onto:region": "London"},
                ),
            ),
            relations=(
                RelationSpec(
                    "r_stapleton_london",
                    "stapleton",
                    "onto:located_at",
                    "london",
                    "Mexborough Private Hotel, in Craven",
                    valid_interval=ValidInterval(start=OCT_2, end=OCT_5),
                ),
            ),
        ),
    )
