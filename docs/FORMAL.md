# Formal problem and algorithm

## Setting

A team of agents $1..N$ finishes a set of tasks with prerequisite graph $G$. The project state is a set of components (files), each with a version $v_j$. Task $i$ holds a **view** $u_i$: the version of each component its agent last synchronised with. Task $i$ is *stale* in $j$ when $u_{ij} < v_j$.

When work lands, it emits changes. A change $c$ has a kind $\kappa(c)$ in {documentation, addition, internal, optional argument, signature, removal}, a size $s_c$ and a component. Notices of changes arrive late, more than once, out of order or never.

Each pair $(i, c)$ has a hidden binary variable $H_{ic}$: would work done under the old view fail once merged with $c$? The agent sees features $x_{ic}$: the kind, whether the consumer names a changed symbol, whether the dependency was declared, and $\log s_c$.

This is a Dec-POMDP with a communication cost: hidden state $(v, H)$, local observations (views and notices), a shared reward (correct integrated tasks) and a token budget $B$. Solving it exactly is intractable, so ShareWave solves a sequence of one-step problems.

**Objective.** Maximise expected correct tasks per token, subject to total tokens $\le B$ and hard constraints that are never traded off:

1. a revised human requirement is read before work continues,
2. an open question to a human blocks the tasks that depend on it,
3. a task is complete only if its check passes on the merged code,
4. only a human revises requirements or approves promotion.

## The one-step decision

At a check-in, task $i$ has effort $E$, tokens already spent $D$, waiting dependents $m$ and unseen changes $C$. With $p_c = P(H_{ic} = 1 \mid x_{ic})$ and $P(S) = 1 - \prod_{c \in S}(1 - p_c)$:

| Action | Expected cost |
| --- | --- |
| carry on | $P(C)\,L_\text{late}$ |
| refresh on $S$ | $\lambda(r + \sum_{S} s_c) + P(S)\,L_\text{early} + P(C \setminus S)\,L_\text{late}$ |
| test-merge | $\lambda k_v + P(C)\,\sigma\,[\lambda(r + \sum p_c s_c) + L_\text{early}] + P(C)(1 - \sigma)\,L_\text{esc}$ |
| read notices $S$ | $\lambda k_j|S|$ plus the refresh and loss terms, weighted by the judge's error rates |

$r$ is the cost of reloading context, $\sigma$ the chance that tests expose a real break, $L_\text{early} = \alpha D$, and
$L_\text{late} = \sigma(\beta E + \delta E \min(m, 5) + r) + (1 - \sigma)L_\text{esc}$. $\alpha$ and $\beta$ are learned running means. $\lambda \ge 1$ is a price on coordination tokens that rises as the paced allowance runs out.

For a given size of $S$, the changes with the highest $p_c$ are used, so only $|C|$ sets are tried. The independence in $P(S)$ is an approximation.

## Learning

$p_c = \text{sigmoid}(w^\top x_{ic})$ with a Gaussian posterior over $w$, updated online after each label by an extended Kalman step. The starting posterior comes from the development half of the code-history study, widened by the number of rows per commit because rows from one commit are not independent.

**Labels by replay.** Let $z$ be the snapshot of task $i$'s work before it refreshes.

- *Forward:* if $z$ passes its own check, merge $z$ with $c$ and run the check. $\hat H_{ic} = 1$ if it fails.
- *Reverse:* if the agent refreshed before writing anything, put the old version of $c$'s component under the finished work and run the check. $\hat H_{ic} = 1$ if it fails. This is a proxy: it asks whether old and new are incompatible for this consumer.
- No label is made when $z$ is empty or fails alone. If one commit made several changes and only some are named by the consumer, only those are blamed.

**Placement (`cfac_sched`).** With $\bar h$ the learned harm rate of changes to declared dependencies, starting task $i$ beside $n_d$ running tasks that touch what it depends on, and $n_s$ that share a file with it, costs an expected $\beta E\,(1 - (1 - \bar h)^{n_d + n_s/4})$. The scheduler takes the cheapest ready task, and leaves the agent idle if even that exceeds 5% of the task's effort.

## What can be said for certain

**1. Learning only from failures can lock in.** Consider refresh against carry on, with threshold $\tau = r / L$. Suppose labels arise only after carrying on, and the policy is greedy.

*If $p_0(x) > \tau$ for every $x$, the policy refreshes forever, whatever the true harm rate is.* No label ever arrives, so the posterior never moves. When harm is truly 0 the regret is $r$ per decision, linear in time. $\square$

With replay, a label with the same distribution arrives after either action. The choice no longer affects what is learned, exploration is unnecessary, and the problem becomes online logistic regression followed by a threshold.

**2. Calibration bounds the loss.** For refresh against carry on, acting on $\hat p$ instead of $p$ costs at most $L\,|\hat p - p|$ in expectation. If the two actions agree the cost is zero. If not, $\tau$ lies between $p$ and $\hat p$, and the cost is $L\,|p - \tau| \le L\,|\hat p - p|$. $\square$

**3. A limit on any coordination policy.** Let $\rho$ be the share of a baseline's tokens spent on coordination and rework. A policy that finishes the same correct tasks can raise correct work per token by at most $\rho / (1 - \rho)$, reached when both vanish. In the confirmation study $\rho = 0.185$ for the strongest baseline, which gives 23%. $\square$

None of these is a new theorem. The first is the known one-sided feedback ("apple tasting") problem, the second is the usual cost-sensitive plug-in bound, and the third is arithmetic. What we add is the way of obtaining the missing label in this setting.

**Not guaranteed:** labels are wrong where tests are weak, replay judges a whole commit at once, the harm rate may drift, and the one-step choice ignores future information. No optimality claim is made for the full problem.
