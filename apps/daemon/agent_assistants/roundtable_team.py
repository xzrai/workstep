"""Resolve a role-center team into member drafts in an I/O worker."""
from services.prompt_sections import prompt_section


def member_drafts(team_id):
    from services.role_center import role_center

    try:
        team = role_center.get_team(team_id)
        drafts = []
        for entry in team["members"]:
            role = role_center.get_role(entry["role_id"])
            prompt = "\n".join(prompt_section(tag, body) for tag, body in (
                ("role_prompt", role["prompt"]), ("team_member_duty", entry["duty"]),
                ("team_guidance", team["prompt"]),
            ) if body)
            if len(role["name"]) > 40:
                raise ValueError("Roundtable expert team member name exceeds 40 characters")
            if len(prompt) > 200_000:
                raise ValueError("Roundtable expert team member prompt exceeds 200000 characters")
            drafts.append((role["name"], {"role": (entry["duty"].strip() or team["name"])[:80], "prompt": prompt}))
        return drafts
    except FileNotFoundError as exc:
        raise ValueError("Role or expert group not found") from exc
