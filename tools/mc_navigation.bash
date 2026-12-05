# Sourced by interactive bash; only active inside MC's own subshell.
if [[ -n ${MC_SID:-} && -z ${MCBINDER_MC_NAV_PID:-} ]] && [[ -z $(trap -p USR1) ]]; then
    export MCBINDER_MC_NAV_PID=$BASHPID
    _mcbinder_mc_navigate() {
        local request="${XDG_RUNTIME_DIR:-/tmp}/mcbinder-nav-$UID/$BASHPID" target
        [[ -f $request && -O $request && ! -L $request ]] || return 0
        IFS= read -r target < "$request"
        command rm -f -- "$request"
        [[ -d $target ]] && builtin cd -- "$target"
        return 0
    }
    trap '_mcbinder_mc_navigate' USR1
fi
