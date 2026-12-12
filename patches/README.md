# scx_kev patch

`scx_kev.patch` adds `scheds/rust/scx_kev` to the upstream sched-ext tree.
It applies to https://github.com/sched-ext/scx at commit
`5e758e9ebb4d4e207f714aa4ec4e3d2e6696534a`:

    git clone https://github.com/sched-ext/scx.git
    git -C scx checkout 5e758e9ebb4d4e207f714aa4ec4e3d2e6696534a
    git -C scx apply ../patches/scx_kev.patch
