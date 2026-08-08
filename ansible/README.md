# Deploying to the Swarm cluster

Three files, that's the whole thing:

| File | What it's for |
|---|---|
| `ansible.cfg` | Settings — which inventory to use, which SSH key, which user |
| `hosts` | The list of servers (the "inventory") |
| `deploy.yml` | The playbook that ships the app |

## One-time setup

**1. Put your SSH key here and lock down its permissions.**

```bash
cp ~/Downloads/private-key.pem apps/ansible/private-key.pem
chmod 600 apps/ansible/private-key.pem
```

SSH refuses to use a key that other users can read, so the `chmod` is not optional.
The key is already in `.gitignore` — never commit it.

**2. Check you can reach every server.**

```bash
cd apps/ansible
ansible all -m ping
```

You want `SUCCESS` for all six hosts. If one times out, it's a firewall or a
wrong IP — fix that before going further.

## Deploying

**Normally you don't run this yourself** — the GitLab pipeline runs it for you
on every push to `main`. See `.gitlab-ci.yml`.

The playbook logs the manager into your GitLab registry, copies `stack.yml`
up, runs `docker stack deploy`, and waits until every replica is actually
running before it reports success.

There is nothing to edit before the first deploy. GitLab sets these four
variables in every pipeline job automatically:

| Variable | What it holds |
|---|---|
| `CI_REGISTRY` | your registry host, e.g. `registry.mygitlab.com:5050` |
| `CI_REGISTRY_IMAGE` | full image path for this project |
| `CI_REGISTRY_USER` | a username valid only for that one job |
| `CI_REGISTRY_PASSWORD` | the matching token |

The playbook reads them straight from the environment, so no registry address
is written down anywhere.

### Running it by hand

Outside a pipeline those variables don't exist, so supply them yourself:

```bash
cd apps/ansible

ansible-playbook deploy.yml \
  -e registry=registry.mygitlab.com:5050 \
  -e registry_image=registry.mygitlab.com:5050/sunrise/weekend \
  -e registry_user=YOUR_USER \
  -e registry_password=YOUR_TOKEN \
  -e image_tag=1.0.3
```

For the token, use a GitLab **Deploy Token** or a Personal Access Token with
the `read_registry` scope. Don't use your account password.

If you forget one, the playbook stops immediately and tells you which.

## Useful commands

Run these on a manager (`ssh -i private-key.pem ubuntu@<manager-ip>`):

```bash
docker stack services sunrise      # is everything running?
docker service logs sunrise_api -f # tail the app logs
docker service ps sunrise_api      # per-container detail, incl. crash reasons
```

## Things that commonly go wrong

**`no such host` / connection timeout** — the IP in `hosts` is wrong or the
security group blocks port 22 from your machine.

**`Permission denied (publickey)`** — wrong key, or the key isn't `chmod 600`,
or the server's login user isn't `ubuntu` (change `remote_user` in `ansible.cfg`).

**Workers can't pull the image** — we only run `docker login` on one manager,
so how do the other four nodes pull from a private registry? The answer is the
`--with-registry-auth` flag on `docker stack deploy`. It takes the login from
the manager and ships it to every node along with the service definition.
Deploy by hand and forget that flag, and you get the classic symptom: the
manager's replica runs fine, the worker replicas sit at `0/1` forever.

**Workers pulled fine at first, then broke weeks later** — same area, different
cause. Swarm *stores* the credentials from `--with-registry-auth` and reuses
them whenever it reschedules a container. If you deployed with GitLab's
built-in `CI_REGISTRY_PASSWORD`, that token died when the pipeline job ended,
so the stored copy is now useless. Deploy with a long-lived **Deploy Token**
(`read_registry` scope) instead — that is what `DEPLOY_USER` / `DEPLOY_TOKEN`
are for in `.gitlab-ci.yml`.

**Replicas stuck at `0/3`** — the image tag doesn't exist in the registry, or
the container is crashing on boot. Run `docker service ps sunrise_api --no-trunc`
on a manager to see the real error.

## What this does NOT do

This playbook assumes the cluster already exists — Docker installed, `docker
swarm init` already run, workers already joined. It only ships the app.
Setting up the cluster itself is a separate job.
