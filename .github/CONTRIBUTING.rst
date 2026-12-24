Contributing to PyFlow
==============================

Thanks!
--------
First, thank you for your interest in contributing to our project! 
We welcome contributions from the community, and we appreciate your 
efforts to help improve PyFlow.

Before contributing:
--------------------
1. Before you start to contribute, especially before opening a pull request,
   please make sure that you have already opened an issue to discuss the
   changes you want to make. This will help us understand your intentions and
   provide feedback before you start working on the code, tests or docs etc.,
   or your PR may be closed without review. In addition, please add the issue
   number or the URL in the description of your pull request, so we can easily
   track the related issue and PR.

2. Please make sure that you have already forked the PyFlow
repository.

3. After you have forked the repository, please clone it to your local machine:

.. code-block:: bash

   git clone https://github.com/<your-username>/PyFlow.git
   cd ./PyFlow

4. If there are new commits in the upstream repository that your fork
does not have, please pull the latest changes to avoid merge conflicts:

.. code-block:: bash

   git pull origin main --rebase

5. Create a new branch for your changes
   (Make sure the branch name is descriptive of the changes you are making):

.. code-block:: bash

   git checkout -b <your-branch-name>

6. When you have made your changes, commit and push them with a clear
   and descriptive commit message:

.. code-block:: bash

   git add <changed-files>
   git commit -m "Describe your changes here"
   git push origin <your-branch-name>

7. Finally, open a pull request to the original repository.

Developing by agents:
---------------------

For the developers and the reviewers who want to work by the agents have to read the `AGENTS.md` first.

The optional ``agents`` group installs Ruff and jscpd for code reviews.
Run Semgrep separately with uvx. For uv and pip installation instructions, see
`Optional tools for agent development and audits
<../README.md#optional-tools-for-agent-development-and-audits>`_.

There are two kinds of prompt templates which you can copy and complete to send to the agents.

- For each stage of the incremental development process, copy the corresponding sections from `docs/prompt_templates/prompt_templates.dev.md` and send them to the Agent.
- For each stage of the audit development process, copy the corresponding sections from `docs/prompt_templates/prompt_templates.audit.md` and send to the Agent.

The wording is merely a format guideline. Whether it is valid or not shall be determined by the inspection items in each stage of this document.

Documentation and style:
------------------------

Public Python interfaces need a docstring that follows ``docs/source/DOCSTRING_GUIDE.md``
(Google style: summary line, ``Args``, ``Returns``, ``Raises``); C comments follow
the Doxygen rules in that same file. The guide is the single source of truth for
structure and wording, and ``docs/source/MAP.md`` maps where each kind of document
belongs.

Run the checks that CI runs before you push:

.. code-block:: bash

   uvx ruff check     # style, including the docstring rules configured in pyproject.toml
   uvx interrogate    # public-API docstring coverage ratchet

For agent reviews, follow the `Ruff comparison procedure
<../docs/rules/acceptance.md#ruff-plr1702>`_ on both snapshots.
PLR1702 flags control blocks nested more than three levels deep in all Python
files, including tests, tools and scripts. Review each changed path in context
under D4, counting statements and expressions together even when Ruff is silent.
List existing findings exposed by the wider scope separately. Existing diagnostics do not
set a quota. CI currently runs Ruff through its own action and allows the lint
step to fail. Its version and results can differ from the local locked run.

Docstrings carry the API detail (arguments, return values, exceptions); files
under ``docs/source/`` carry module purpose, tutorials and architecture only. Design
decisions belong in ``docs/source/design/`` (``docs/source/templates/adr.md``), per-PR change
notes in ``docs/source/changes/`` (``docs/source/templates/change-note.md``), and
``.github/PULL_REQUEST_TEMPLATE.md`` asks about both when you open the pull
request.
