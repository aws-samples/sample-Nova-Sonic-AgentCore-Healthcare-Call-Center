# Contributing Guidelines

Thank you for your interest in contributing to our project. Whether it's a bug report, new feature, correction, or additional
documentation, we greatly value feedback and contributions from our community.

Please read through this document before submitting any issues or pull requests to ensure we have all the necessary
information to effectively respond to your bug report or contribution.


## Reporting Bugs/Feature Requests

We welcome you to use the GitHub issue tracker to report bugs or suggest features.

When filing an issue, please check existing open, or recently closed, issues to make sure somebody else hasn't already
reported the issue. Please try to include as much information as you can. Details like these are incredibly useful:

* A reproducible test case or series of steps
* The version of our code being used
* Any modifications you've made relevant to the bug
* Anything unusual about your environment or deployment


## Contributing via Pull Requests
Contributions via pull requests are much appreciated. Before sending us a pull request, please ensure that:

1. You are working against the latest source on the *main* branch.
2. You check existing open, and recently merged, pull requests to make sure someone else hasn't addressed the problem already.
3. You open an issue to discuss any significant work - we would hate for your time to be wasted.

To send us a pull request, please:

1. Fork the repository.
2. Modify the source; please focus on the specific change you are contributing. If you also reformat all the code, it will be hard for us to focus on your change.
3. Ensure local tests pass.
4. Commit to your fork using clear commit messages.
5. Send us a pull request, answering any default questions in the pull request interface.
6. Pay attention to any automated CI failures reported in the pull request, and stay involved in the conversation.

GitHub provides additional document on [forking a repository](https://help.github.com/articles/fork-a-repo/) and
[creating a pull request](https://help.github.com/articles/creating-a-pull-request/).


## Local validation

CI uses Node.js 22 and Python 3.12. Run these checks before submitting a change:

```bash
cd frontend
npm ci --no-audit --no-fund
npm run lint
npm run build
./node_modules/.bin/tsc -p tsconfig.node.json --noEmit --tsBuildInfoFile node_modules/.cache/tsconfig.node.tsbuildinfo
cd ..
```

In a Python 3.12 virtual environment, install the backend, infrastructure, CI, and
test requirements together. On Ubuntu, first install `gcc`, `libc6-dev`, and
`portaudio19-dev`; on macOS, install PortAudio and the Xcode command-line tools.

```bash
python -m pip install -r backend/requirements.txt -r infrastructure/requirements.txt -r requirements-ci.txt -r backend/requirements-test.txt
python -m pip check
python -m ruff check --no-cache backend infrastructure
python -m compileall -q backend infrastructure
PYTHONPATH=backend AWS_EC2_METADATA_DISABLED=true python -c "import agent"
python -m pytest -q -p no:cacheprovider
```

These checks need no AWS credentials. They check installation, lint, types,
build output, and Python imports. The backend tests use synthetic data to verify
patient ownership, call isolation, denied-call side effects, and conditional
booking writes through real Strands tool dispatch with mocked AWS services.
There is no automated browser or audio E2E coverage. Docker builds, CDK synthesis,
and deployed AWS behavior are not checked.

CI uses the same Ruff version as `.pre-commit-config.yaml` without automatic
fixes. The existing pre-commit formatter and pylint checks still have baseline
failures that need a separate cleanup before they can become CI gates.

The frontend's Ajv and minimatch overrides are scoped to the major versions
requested by their consumers. Forcing a newer major globally breaks ESLint 8.

## Finding contributions to work on
Looking at the existing issues is a great way to find something to contribute on. As our projects, by default, use the default GitHub issue labels (enhancement/bug/duplicate/help wanted/invalid/question/wontfix), looking at any 'help wanted' issues is a great place to start.


## Code of Conduct
This project has adopted the [Amazon Open Source Code of Conduct](https://aws.github.io/code-of-conduct).
For more information see the [Code of Conduct FAQ](https://aws.github.io/code-of-conduct-faq) or contact
opensource-codeofconduct@amazon.com with any additional questions or comments.


## Security issue notifications
If you discover a potential security issue in this project we ask that you notify AWS/Amazon Security via our [vulnerability reporting page](http://aws.amazon.com/security/vulnerability-reporting/). Please do **not** create a public github issue.


## Licensing

See the [LICENSE](LICENSE) file for our project's licensing. We will ask you to confirm the licensing of your contribution.