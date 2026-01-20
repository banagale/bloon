# Bloon Skill

This directory contains the Claude Code skill for Bloon task management.

## Canonical Location

This skill is version-controlled in the **bloon repository** at:
```
~/code/projects/bloon/skill/
```

## Symlink Setup

The skill is available to Claude Code via symlinks:

```
~/.claude/skills/bloon -> ~/code/projects/bloon/skill
~/code/projects/agent-setup/templates/skills/bloon -> ~/code/projects/bloon/skill
```

The agent-setup symlink ensures the skill appears in the skill inventory for reference, while the bloon repo remains the source of truth.

## Editing

Always edit `SKILL.md` in this directory. Changes propagate immediately to Claude Code via the symlink.
