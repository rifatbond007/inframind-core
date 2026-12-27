# Remote mode (D31): forward the goals and variables as one `make` call to the codespace.

REMOTE_LOCAL_GOALS := remote-on remote-off remote-status codespace-%
_REMOTE_GOALS      := $(or $(MAKECMDGOALS),help)
FORWARD_GOALS      := $(filter-out $(REMOTE_LOCAL_GOALS),$(_REMOTE_GOALS))
FORWARD_VARS       := $(filter-out INFRAMIND_REMOTE=%,$(-*-command-variables-*-))

ifneq ($(FORWARD_GOALS),)
_FIRST_GOAL := $(firstword $(FORWARD_GOALS))
.DEFAULT_GOAL := $(_FIRST_GOAL)
.PHONY: $(FORWARD_GOALS)

$(_FIRST_GOAL):
	@bash scripts/codespace.sh run $(FORWARD_GOALS) $(FORWARD_VARS)

# The other goals were forwarded together with the first one.
$(filter-out $(_FIRST_GOAL),$(FORWARD_GOALS)): $(_FIRST_GOAL) ; @:
endif
