# Completion of pkgkiln and pkgkiln-dev for fish, which takes it for ./pkgkiln-dev as well. Either in
# ~/.config/fish/config.fish: pkgkiln completion fish | source
# or saved as pkgkiln.fish and pkgkiln-dev.fish in ~/.config/fish/completions, where fish loads a
# command's completions by its name. The candidates come from the program itself
# (pkgkiln __complete), so they always match the checkout's commands.

function __pkgkiln_complete
    set -l words (commandline -opc)
    set -l current (commandline -ct)
    set -l lines ($words[1] __complete $words[2..-1] "$current" 2>/dev/null)
    switch "$lines[1]"
        case :files
            __fish_complete_path "$current"
        case :dirs
            __fish_complete_directories "$current"
        case '*'
            printf '%s\n' $lines
    end
end

complete -c pkgkiln -f -a '(__pkgkiln_complete)'
complete -c pkgkiln-dev -f -a '(__pkgkiln_complete)'
