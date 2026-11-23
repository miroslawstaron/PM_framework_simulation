# Specification for the simulator of the P(M) framework
I need a visual simulator for educational purposes. It needs to take the real data from AIDev dataset, as specified in the paper in this folder.

I should be able to replay the incoming PRs and see how the framework classifies them. I should be able to use different speeds.

I want to demonstrate the problem and the solution. It should be something like that:
1. The main screen should be a visual representation of a CI/CD pipeline, where I can see incoming PRs
2. The PRs should be marked either as control-plane or as data-plane, as in the paper
3. the parameters of the P(M) framework should be on the right-hand side from that image
4. The visualization of how the risk accumulates (or something similar) should be in a diagram over time below the visualization
5. The numbers should also be calcuated per PR and shown under the PR


Use the visual identity from the logotype in the folder. Use this template for the website: Design: [Pulse](https://zumatools.com/website-templates/saas-landing/) by ZumaTools

The data should be downloaded and cached from the AIDev datasets - both the one that I used for the paper and if there are new ones, I should be able to use the new one.

## Implementation rules
1. Always add a readme.md file
2. Always add licenses
3. Always add link to the original paper: https://arxiv.org/pdf/2611.23251
