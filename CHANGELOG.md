# Changelog

## 0.1.0 (2026-12-07)


### Features

* add a Docker Compose demo ([23e51f7](https://github.com/r671h/restorecheck/commit/23e51f752b66dce7291c5b5f11e8293a19954f1e))
* add a Helm chart ([c80d8c8](https://github.com/r671h/restorecheck/commit/c80d8c87442288478ba3f3c35fa3d318c6f5398f))
* add backup and database checks ([2db9351](https://github.com/r671h/restorecheck/commit/2db935138e5115ec0e256a0e1ce7f8791d213e02))
* add local and S3 backup sources ([a10b882](https://github.com/r671h/restorecheck/commit/a10b882d168b04b55efff5fb8c617743f82958b4))
* add project skeleton with CLI, logging and exit codes ([7cad50c](https://github.com/r671h/restorecheck/commit/7cad50cf7f70c91496469117d2c5489f79de99df))
* add Prometheus alert rules and a Grafana dashboard ([9faeba5](https://github.com/r671h/restorecheck/commit/9faeba58ad71cb5a3af527eeadfba361add0f084))
* add the docker restore engine ([c87ae24](https://github.com/r671h/restorecheck/commit/c87ae24757275792073d4dee53faff97d78f1add))
* add the state file ([fca3d3d](https://github.com/r671h/restorecheck/commit/fca3d3dd12e6791dc539261a68c6b7047e650898))
* add validate-config and schema commands ([2264c0a](https://github.com/r671h/restorecheck/commit/2264c0a7db922329f737fd657c426c286c846334))
* build a container image ([10b1d6a](https://github.com/r671h/restorecheck/commit/10b1d6a849b69a143f64302aeaa914c8d2b6aaa1))
* describe every configuration key in the JSON schema ([f8dd7b7](https://github.com/r671h/restorecheck/commit/f8dd7b7f370019568210a4afa6abf46636b1cabd))
* export Prometheus metrics ([b94bc9a](https://github.com/r671h/restorecheck/commit/b94bc9ab7c252eaeda664c8d53dafc49fcc4b8ac))
* fill serve metrics from the state file on start ([afb5611](https://github.com/r671h/restorecheck/commit/afb561167b9423c56a437e8816faad436f1fbc6c))
* implement the cleanup command ([a8f3829](https://github.com/r671h/restorecheck/commit/a8f3829099061d56ffd50ff8033fdf46904f3c94))
* implement the run command ([4304364](https://github.com/r671h/restorecheck/commit/43043645e429af2378e4826925458befe91a7f08))
* implement the serve command ([866d383](https://github.com/r671h/restorecheck/commit/866d3839f74e4610c3a582f635d5e6f663be4325))
* load and validate the configuration file ([fd6903f](https://github.com/r671h/restorecheck/commit/fd6903f81a437d21655e4167ef683c32c256e3e2))
* publish outputs after a run ([8265d36](https://github.com/r671h/restorecheck/commit/8265d369fcaa71aa364b74a754416b2993e3f397))
* restore into an external PostgreSQL ([7f30b25](https://github.com/r671h/restorecheck/commit/7f30b255b744c4ad396951aa6eb4c6c765b5014c))
* run targets in the background with per-target locks ([93c42e7](https://github.com/r671h/restorecheck/commit/93c42e714aec8bb1d1ed18994de618c36c46a238))
* schedule targets from their cron expressions ([40a4713](https://github.com/r671h/restorecheck/commit/40a4713c97afde8ccf60931b63a8418e90030f3e))
* send notifications ([55d60d1](https://github.com/r671h/restorecheck/commit/55d60d1ae28a6788ecfcb3e09980f5ae90da7d99))
* serve metrics, health checks and a run trigger over HTTP ([e6086bc](https://github.com/r671h/restorecheck/commit/e6086bc5421202af364c7cc9fadb180ddf7a3bfd))
* write the JSON report to a file ([4d2483f](https://github.com/r671h/restorecheck/commit/4d2483f0c3234c9063fdafafed6b98f7b7323b26))


### Bug fixes

* apply Debian security updates and remove pip from the image ([e279fb8](https://github.com/r671h/restorecheck/commit/e279fb8eacfad62978da94fe0021d8b06b0e7da3))
* collect metrics consistently while a result is recorded ([b93e4af](https://github.com/r671h/restorecheck/commit/b93e4af2b3bbb8e34ecd511eff125fba2f628eec))
* colour dashboard results and count verifications per interval ([83aa44b](https://github.com/r671h/restorecheck/commit/83aa44b5037c497fadd19fc5cd1b3b9b7b8d00b3))
* describe the age in BackupTooOld as the age up to now ([7e590c5](https://github.com/r671h/restorecheck/commit/7e590c5e3bdb6b9c9dcf9f7bb4196f2f1f5eca95))
* discard results of restores stopped by the serve shutdown ([e491c10](https://github.com/r671h/restorecheck/commit/e491c10156d8101501bf63532825c8b52036b9e3))


### Documentation

* add a quick start and mark phase 5 done ([b1669f2](https://github.com/r671h/restorecheck/commit/b1669f2eb331488acb5cc38e839fb6d13db3258d))
* add a release checklist and mark the documentation of phase 11 done ([4bfe2be](https://github.com/r671h/restorecheck/commit/4bfe2be83d273f6ee76819f4ed4dbbecf2277b53))
* add example configuration ([094e359](https://github.com/r671h/restorecheck/commit/094e35984536f872c245423c4dc96c8743ae4996))
* add readme, license, security policy and contributing guide ([3846752](https://github.com/r671h/restorecheck/commit/38467521ae63e72f3055154ef73107aba0eedb4a))
* add specification and work plan ([dc16a07](https://github.com/r671h/restorecheck/commit/dc16a07a24ee5b2c839c1b9af3dbb164ae9baaba))
* build a documentation site with a generated configuration reference ([241d7bb](https://github.com/r671h/restorecheck/commit/241d7bb0c05c7ce5c76435eb2ebb3905a6e02368))
* describe outputs and mark phase 6 done ([98734cb](https://github.com/r671h/restorecheck/commit/98734cbeb8175e5e293fccf2b2e2234dc02bdc48))
* describe releases and how to verify them, mark phase 10 done ([e8fec8b](https://github.com/r671h/restorecheck/commit/e8fec8b98e8927d1de776f323bcf947d215e0463))
* describe restorecheck in Kubernetes and mark phase 9 done ([3cbfa16](https://github.com/r671h/restorecheck/commit/3cbfa16b6f0ef548c283de3b2ec2df7ac3288f74))
* describe serve and mark phase 7 done ([53b30bf](https://github.com/r671h/restorecheck/commit/53b30bf9eeaf6d67fb62a59ad218319a8c094791))
* describe the image and the demo, mark phase 8 done ([4b8ee76](https://github.com/r671h/restorecheck/commit/4b8ee76a23a878037949baf7f69e91457f95c0a3))
* document backup sources and mark phase 3 done ([6bf5cb4](https://github.com/r671h/restorecheck/commit/6bf5cb4d12a1559a84151f7ab749850584ac22df))
* document configuration rules and mark phase 2 done ([6363f61](https://github.com/r671h/restorecheck/commit/6363f61824d151850f519705bf9f224eb5158c8f))
* document the docker engine and mark phase 4 done ([976740c](https://github.com/r671h/restorecheck/commit/976740cfe7c2a0886fa3bbce9ba577c889a337da))
* mark phase 1 done ([c131cd6](https://github.com/r671h/restorecheck/commit/c131cd601bf297bf9008bd952739eb3fd87fec74))
* rewrite the README ([86688c3](https://github.com/r671h/restorecheck/commit/86688c361c8cf5f4a0375ac4231d2f26672f5c04))
* say that serve also writes the textfile and pushes ([ed46d6c](https://github.com/r671h/restorecheck/commit/ed46d6cf6982e37726bf976c7637ccf3eb3670fd))
