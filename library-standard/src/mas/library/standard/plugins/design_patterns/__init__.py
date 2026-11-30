#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Design-pattern plugins (OSS)."""

from mas.library.standard.plugins.design_patterns.adversarial_debate import (  # noqa: F401
    DeterministicAdversarialDebatePlugin,
)
from mas.library.standard.plugins.design_patterns.linear import (  # noqa: F401
    DeterministicLinearPlugin,
)
from mas.library.standard.plugins.design_patterns.moderated_rounds import (  # noqa: F401
    ModeratedRoundsPlugin,
)
from mas.library.standard.plugins.design_patterns.orchestrated_rounds import (  # noqa: F401
    DeterministicOrchestratedRoundsPlugin,
)
from mas.library.standard.plugins.design_patterns.parallel import (  # noqa: F401
    DeterministicParallelPlugin,
)
from mas.library.standard.plugins.design_patterns.single import (  # noqa: F401
    DeterministicSingleAgentPlugin,
)
from mas.library.standard.plugins.design_patterns.staged_debate import (  # noqa: F401
    DeterministicStagedDebatePlugin,
)
from mas.library.standard.plugins.design_patterns.state_machine import (  # noqa: F401
    StateMachinePlugin,
)
from mas.library.standard.plugins.design_patterns.supervised import (  # noqa: F401
    DeterministicSupervisedPlugin,
)
from mas.library.standard.plugins.design_patterns.verifier import (  # noqa: F401
    DeterministicVerifierPlugin,
)
from mas.library.standard.plugins.design_patterns.voting import (  # noqa: F401
    DeterministicVotingPlugin,
)
