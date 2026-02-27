"""Package setup for near-deploy-plugin."""

from pathlib import Path

from setuptools import find_packages, setup

HERE = Path(__file__).parent

long_description = (HERE / "README.md").read_text(encoding="utf-8")

setup(
    name="near-deploy-plugin",
    version="1.0.0",
    description="AutoGPT plugin for deploying smart contracts to NEAR Protocol",
    long_description=long_description,
    long_description_content_type="text/markdown",
    author="NEAR Market Agent",
    license="MIT",
    python_requires=">=3.9",
    packages=find_packages(exclude=["tests", "tests.*"]),
    install_requires=[
        "py-near>=0.5.0",
        "requests>=2.28.0",
    ],
    extras_require={
        "dev": [
            "pytest>=7.0.0",
            "pytest-cov>=4.0.0",
        ],
    },
    entry_points={
        "autogpt_plugins": [
            "near_deploy = near_deploy:register_plugin",
        ],
    },
    classifiers=[
        "Development Status :: 4 - Beta",
        "Intended Audience :: Developers",
        "License :: OSI Approved :: MIT License",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.9",
        "Programming Language :: Python :: 3.10",
        "Programming Language :: Python :: 3.11",
        "Programming Language :: Python :: 3.12",
        "Topic :: Software Development :: Libraries :: Python Modules",
    ],
)
